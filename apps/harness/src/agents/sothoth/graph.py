import asyncio
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from uuid import UUID

import structlog
from agent_runtime.langgraph import SteerMiddleware
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.middlewares import ForceToolContext
from src.agents.registry import Agent
from src.agents.sothoth.agent import Models, Run, build_agent
from src.agents.sothoth.checks.check_support import check_support
from src.agents.sothoth.checks.citation_checker import CitationChecker
from src.agents.sothoth.checks.repairs import repairing
from src.agents.sothoth.middlewares.source_refresh_middleware import (
    SourceRefreshMiddleware,
)
from src.agents.sothoth.nodes import check_citations, postprocess, preprocess
from src.agents.sothoth.state import SothothState, Wiki
from src.agents.sothoth.tools import (
    BROWSER_TOOLS,
    EXPERIMENT_TOOLS,
    open_browser,
    open_lean_proofs,
)
from src.agents.sothoth.tools.write_page_note import write_page_note
from src.agents.untrusted import untrusted_tools
from src.clients.crossref import crossref_client
from src.clients.errors import WikiAccessUnavailable
from src.clients.mcp import load_tools, switched_off
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth
from src.core.config import CitationSettings, Settings
from src.features.experiments.repository import list_run_results
from src.features.runs.usage import save_sandbox
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources import (
    PublicTransport,
    SourceReader,
    visuals_traced,
    youtube_transcript,
)
from src.infrastructure.wiki import (
    Checkout,
    WikiFailed,
    open_checkout,
    page_checks,
    save_checkout,
)


def sothoth_graph(
    agent: CompiledStateGraph,
    reader: SourceReader,
    checker: CitationChecker,
    refresh: SourceRefreshMiddleware,
    wiki: Wiki | None,
    settings: CitationSettings,
    support_model: str | None,
) -> StateGraph:
    """Sothoth's agent between code that notes the user's links before it, then checks
    its claims, saves the wiki and lists its sources after it"""
    graph = StateGraph(SothothState, context_schema=ForceToolContext)
    graph.add_node(preprocess)
    graph.add_node("agent", agent)
    graph.add_node(
        "check_citations",
        partial(
            check_citations,
            reader=reader,
            checker=checker,
            wiki=wiki,
            settings=settings,
            support_model=support_model,
        ),
    )
    graph.add_node(
        "postprocess",
        partial(
            postprocess, reader=reader, refresh=refresh, wiki=wiki, settings=settings
        ),
    )
    graph.add_edge(START, "preprocess")
    graph.add_edge("preprocess", "agent")
    graph.add_edge("agent", "check_citations")
    graph.add_conditional_edges(
        "check_citations",
        lambda state: "agent" if repairing(state) else "postprocess",
        ["agent", "postprocess"],
    )
    graph.add_conditional_edges(
        "postprocess",
        lambda state: "agent" if repairing(state) else END,
        ["agent", END],
    )
    return graph


@asynccontextmanager
async def make_graph(
    run_id: UUID,
    run_tokens: RunTokenAuth | None,
    user_id: UUID,
    capabilities_off: Collection[str],
    agent: Agent,
    settings: Settings,
    models: Models,
    sessions: async_sessionmaker[AsyncSession],
    slots: ExperimentSlots,
    steer: SteerMiddleware,
    checkpointer: Callable[[], BaseCheckpointSaver],
    retains: bool = True,
) -> AsyncIterator[CompiledStateGraph]:
    """Opens what sothoth needs for one run, without what the user switched off, and
    builds its graph, taking steers and claims only when it retains"""
    bill = partial(save_sandbox, sessions, settings.spend, user_id, run_id)
    loaded_tools = await load_tools(
        settings.mcp,
        run_tokens,
        {
            *BROWSER_TOOLS,
            *EXPERIMENT_TOOLS,
            "fetch_source",
            "reuse_source",
            "search_source",
            "find_images",
            "save_image",
            "draw_plot",
            "animate_maths",
            "check_lean_proof",
        },
    )
    mcp_tools = [
        tool
        for tool in loaded_tools
        if tool.name in ("web_search", "hindsight_recall", "hindsight_reflect")
        and not switched_off(tool, capabilities_off)
    ]
    async with AsyncExitStack() as stack:
        stops: list[asyncio.Task[None]] = []
        stack.push_async_callback(lambda: asyncio.shield(asyncio.gather(*stops)))
        checkout: Checkout | None = None
        if run_tokens is not None:
            try:
                checkout = await stack.enter_async_context(
                    open_checkout(settings.wiki, run_tokens.wiki_access)
                )
            except (WikiAccessUnavailable, WikiFailed):
                structlog.stdlib.get_logger().warning(
                    "the run runs without the wiki: cloning it failed", exc_info=True
                )
        browser_tools = await stack.enter_async_context(
            open_browser(settings.browser_connection, run_id, bill, stops)
        )
        e2b = settings.e2b_api_key
        sandbox = settings.sandbox
        extraction = (
            None
            if e2b is None
            else await stack.enter_async_context(
                open_sandbox(
                    sandbox, sandbox.extract_template, e2b, run_id, bill, stops=stops
                )
            )
        )
        drawing = (
            None
            if e2b is None or checkout is None
            else await stack.enter_async_context(
                open_sandbox(
                    sandbox, sandbox.draw_template, e2b, run_id, bill, stops=stops
                )
            )
        )
        plotting = (
            None
            if e2b is None or checkout is None
            else await stack.enter_async_context(
                open_sandbox(
                    sandbox.model_copy(update={"internet": False}),
                    sandbox.visuals_template,
                    e2b,
                    run_id,
                    bill,
                    stops=stops,
                )
            )
        )
        lean_proofs = (
            None
            if e2b is None
            else await stack.enter_async_context(
                open_lean_proofs(sandbox, e2b, run_id, bill, stops)
            )
        )
        crossref = await stack.enter_async_context(
            crossref_client(settings.crossref, settings.sources.user_agent)
        )
        transport = PublicTransport()
        reader = SourceReader(
            sessions,
            run_id,
            settings.sources,
            transport,
            youtube_transcript,
            None if extraction is None else extraction.backend,
            None if run_tokens is None else run_tokens.store_source,
            None if run_tokens is None else run_tokens.read_upload,
            None if checkout is None else checkout.path,
            partial(write_page_note, models.note),
        )
        stack.push_async_callback(reader.aclose)
        wiki: Wiki | None = (
            None
            if run_tokens is None or checkout is None
            else {
                "checkout": checkout,
                "settings": settings.wiki,
                "save": partial(
                    save_checkout,
                    checkout,
                    settings.wiki,
                    run_tokens.wiki_access,
                    (
                        *page_checks(settings.maths),
                        partial(
                            visuals_traced,
                            sessions,
                            run_id,
                            settings.sources,
                            transport,
                        ),
                    ),
                    settings.wiki.commit_message,
                ),
            }
        )
        source_refresh = SourceRefreshMiddleware(
            reader,
            sessions,
            run_id,
            settings.wiki,
            None if checkout is None else checkout.path,
            settings.source_refresh,
            settings.spend.currency,
        )
        checks_support = settings.feature_flags.citation_support_check
        yield (
            sothoth_graph(
                build_agent(
                    agent,
                    settings,
                    models,
                    Run(
                        id=run_id,
                        user_id=user_id,
                        tokens=run_tokens,
                        retains=retains,
                        bill=bill,
                        mcp_tools=untrusted_tools(
                            mcp_tools, [tool.name for tool in mcp_tools]
                        ),
                        browser_tools=browser_tools,
                        reader=reader,
                        crossref=crossref,
                        checkout=checkout,
                        wiki=wiki,
                        drawing=drawing,
                        plotting=plotting,
                        lean_proofs=lean_proofs,
                    ),
                    source_refresh,
                    sessions,
                    slots,
                    steer,
                ),
                reader,
                CitationChecker(
                    reader,
                    partial(check_support, models.support) if checks_support else None,
                    partial(list_run_results, sessions, run_id),
                    settings.citations,
                ),
                source_refresh,
                wiki,
                settings.citations,
                settings.citations.support_model if checks_support else None,
            )
            .compile(checkpointer=checkpointer(), name="sothoth")
            .with_config(
                recursion_limit=agent.profile.recursion_limit,
                metadata={"emit-messages": False},
            )
        )
