from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path

import structlog
from dependency_injector import containers, providers
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents import Agent, build_agent
from src.agents.sothoth.check_support import check_support
from src.agents.sothoth.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.notes_middleware import NotesMiddleware
from src.agents.sothoth.redo_edit import redo_edit
from src.agents.sothoth.release_answer import release_answer
from src.agents.sothoth.require_deep_research import require_deep_research
from src.agents.sothoth.sources_middleware import (
    SnippetsMiddleware,
    SourceListMiddleware,
    SourcesMiddleware,
    UncitedReadsMiddleware,
)
from src.agents.sothoth.tool_scope_middleware import ToolScopeMiddleware
from src.agents.sothoth.tools import (
    BROWSER_TOOLS,
    animate_maths_tool,
    draw_plot_tool,
    fetch_source_error,
    fetch_source_tool,
    open_browser,
    reuse_source_tool,
    search_wiki_tool,
)
from src.agents.sothoth.untrusted import untrusted_results
from src.agents.sothoth.visuals import visual_error
from src.agents.sothoth.wiki_first_middleware import WikiFirstMiddleware
from src.agents.sothoth.wiki_middleware import (
    UntrustedWikiMiddleware,
    WikiMiddleware,
)
from src.app.agui import ServedAgent
from src.clients.errors import WikiAccessUnavailable
from src.clients.llm_providers import llm_provider
from src.clients.mcp_hub import hub_tool_error, load_hub_tools
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    BrowserCommand,
    BrowserServer,
    CompletionGateSettings,
    E2BBrowser,
    MathsSettings,
    McpHubSettings,
    SandboxSettings,
    Settings,
    SourcesSettings,
    VisualsSettings,
    WikiSettings,
)
from src.infrastructure.sources import PublicTransport, SourceReader, youtube_transcript
from src.infrastructure.wiki import (
    Checkout,
    WikiFailed,
    open_checkout,
    page_checks,
    save_checkout,
    user_lines,
)


@asynccontextmanager
async def open_sothoth(
    run_id: str,
    run_tokens: RunTokenAuth | None,
    agent: Agent,
    model: Callable[[], BaseChatModel],
    recursion_limit: int,
    checkpointer: Callable[[], BaseCheckpointSaver],
    browser: BrowserCommand | BrowserServer | E2BBrowser,
    hub: McpHubSettings,
    wiki: WikiSettings,
    merge_model: Callable[[], BaseChatModel],
    engine: AsyncEngine,
    sources: SourcesSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr | None,
    gate: CompletionGateSettings,
    support_model: Callable[[], BaseChatModel],
    visuals: VisualsSettings,
    maths: MathsSettings,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds sothoth for one run: a browser, fetch_source, the hub's read-only tools
    offered by skill, a checkout of the user's wiki that is saved when it ends, with
    draw_plot and animate_maths offered by skill when E2B can draw, and the completion
    gate, whose answer the client gets whole once it ends"""
    hub_tools = await load_hub_tools(
        hub,
        run_tokens,
        {*BROWSER_TOOLS, "fetch_source", "reuse_source", "draw_plot", "animate_maths"},
        [untrusted_results],
    )
    async with AsyncExitStack() as stack:
        checkout: Checkout | None = None
        if run_tokens is not None:
            try:
                checkout = await stack.enter_async_context(
                    open_checkout(wiki, run_tokens.wiki_access)
                )
            except (WikiAccessUnavailable, WikiFailed):
                structlog.stdlib.get_logger().warning(
                    "the run runs without the wiki: cloning it failed", exc_info=True
                )
        browser_tools = await stack.enter_async_context(open_browser(browser, run_id))
        extraction = (
            None
            if e2b_api_key is None
            else await stack.enter_async_context(
                open_sandbox(sandbox, sandbox.extract_template, e2b_api_key, run_id)
            )
        )
        visual_tools: list[BaseTool] = []
        if e2b_api_key is not None and checkout is not None:
            drawing = await stack.enter_async_context(
                open_sandbox(
                    sandbox.model_copy(update={"egress": None}),
                    sandbox.visuals_template,
                    e2b_api_key,
                    run_id,
                )
            )
            written: set[Path] = set()
            visual_tools = [
                draw_plot_tool(drawing.backend, checkout.path, visuals, written),
                animate_maths_tool(
                    drawing.backend, checkout.path, visuals, maths, written
                ),
            ]
        reader = SourceReader(
            engine,
            run_id,
            sources,
            PublicTransport(),
            youtube_transcript,
            None if extraction is None else extraction.backend,
            None if run_tokens is None else run_tokens.store_source,
            None if checkout is None else checkout.path,
        )
        tool_calls = [
            ToolErrorMiddleware(
                lambda error, request: (
                    fetch_source_error
                    if request.tool_call["name"] == "fetch_source"
                    else visual_error
                    if request.tool_call["name"] in ("draw_plot", "animate_maths")
                    else hub_tool_error
                )(error, request),
                tools=[*hub_tools, "fetch_source", *visual_tools],
            ),
            *(
                []
                if run_tokens is None
                else [ToolScopeMiddleware("browse", BROWSER_TOOLS, run_tokens)]
            ),
            *(
                []
                if checkout is None
                else [
                    WikiFirstMiddleware(partial(user_lines, wiki, checkout.path)),
                    UntrustedWikiMiddleware(),
                ]
            ),
            SnippetsMiddleware(reader),
        ]
        yield build_agent(
            agent,
            model=model(),
            recursion_limit=recursion_limit,
            tools=[
                *browser_tools,
                fetch_source_tool(reader, sources.page_chars),
                reuse_source_tool(reader, sources.page_chars),
                *(
                    []
                    if checkout is None
                    else [search_wiki_tool(checkout, wiki.search_limit)]
                ),
            ],
            skill_tools=[*hub_tools, *visual_tools],
            middleware=[
                release_answer,
                SourceListMiddleware(reader),
                UncitedReadsMiddleware(reader),
                require_deep_research,
                *tool_calls,
                *(
                    []
                    if run_tokens is None or checkout is None
                    else [
                        notes := NotesMiddleware(checkout.path, wiki.notes_max_chars),
                        WikiMiddleware(
                            partial(
                                save_checkout,
                                checkout,
                                wiki,
                                run_tokens.wiki_access,
                                partial(redo_edit, merge_model, checkout.path),
                                page_checks(maths),
                                wiki.commit_message,
                            ),
                            wiki.max_save_repairs,
                            notes.saved,
                        ),
                    ]
                ),
                SourcesMiddleware(reader),
                CompletionGateMiddleware(
                    reader, partial(check_support, support_model), gate
                ),
            ],
            subagent_middleware=tool_calls,
            checkpointer=checkpointer(),
            wiki=None if checkout is None else checkout.path,
        ).with_config(metadata={"emit-messages": False})


class SothothContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    engine = providers.Dependency(instance_of=AsyncEngine)
    """The engine on the harness's own tables, which hold the sources ledger"""

    model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].family,
        registry.provided["sothoth"].model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model for sothoth's family and model"""

    merge_model = providers.Factory(
        llm_provider,
        settings.provided.wiki.merge_family,
        settings.provided.wiki.merge_model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that redoes a run's wiki edit on a page another edit changed on
    the same lines"""

    support_model = providers.Factory(
        llm_provider,
        settings.provided.completion_gate.support_family,
        settings.provided.completion_gate.support_model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.completion_gate.support_max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that checks whether the source lines a claim cites support
    it"""

    served = providers.Singleton(
        ServedAgent,
        name="sothoth",
        model_provider=registry.provided["sothoth"].model_provider,
        shared_state={"notes": "saved_notes"},
        open_graph=providers.Factory(
            partial,
            open_sothoth,
            agent=registry.provided["sothoth"],
            model=model.provider,
            recursion_limit=settings.provided.recursion_limit,
            checkpointer=checkpointer.provider,
            browser=settings.provided.browser_connection,
            hub=settings.provided.mcp_hub,
            wiki=settings.provided.wiki,
            merge_model=merge_model.provider,
            engine=engine,
            sources=settings.provided.sources,
            sandbox=settings.provided.sandbox,
            e2b_api_key=settings.provided.e2b_api_key,
            gate=settings.provided.completion_gate,
            support_model=support_model.provider,
            visuals=settings.provided.visuals,
            maths=settings.provided.maths,
        ),
    )
    """sothoth served over AG-UI, built for each run"""
