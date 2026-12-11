from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

import structlog
from dependency_injector import containers, providers
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from src.agents import Agent, build_agent
from src.agents.sothoth.redo_edit import redo_edit
from src.agents.sothoth.require_deep_research import require_deep_research
from src.agents.sothoth.tell_subject import tell_subject
from src.agents.sothoth.tool_scope_middleware import ToolScopeMiddleware
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser, search_wiki_tool
from src.agents.sothoth.untrusted import untrusted_results
from src.agents.sothoth.wiki_middleware import WikiMiddleware
from src.app.agui import ServedAgent
from src.clients.errors import WikiAccessUnavailable
from src.clients.llm_providers import llm_provider
from src.clients.mcp_hub import hub_tool_error, load_hub_tools
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    BrowserCommand,
    BrowserServer,
    E2BBrowser,
    McpHubSettings,
    Settings,
    WikiSettings,
)
from src.infrastructure.wiki import (
    PAGE_CHECKS,
    Checkout,
    WikiFailed,
    open_checkout,
    save_checkout,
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
) -> AsyncIterator[CompiledStateGraph]:
    """Builds sothoth for one run: a browser, the hub's read-only tools offered by skill,
    and a checkout of the user's wiki that is saved when the agent ends"""
    hub_tools = await load_hub_tools(
        hub, run_tokens, BROWSER_TOOLS, [untrusted_results]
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
        yield build_agent(
            agent,
            model=model(),
            recursion_limit=recursion_limit,
            tools=[
                *browser_tools,
                *(
                    []
                    if checkout is None
                    else [search_wiki_tool(checkout, wiki.search_limit)]
                ),
            ],
            skill_tools=hub_tools,
            middleware=[
                require_deep_research,
                tell_subject,
                ToolErrorMiddleware(hub_tool_error, tools=hub_tools),
                *(
                    []
                    if run_tokens is None
                    else [ToolScopeMiddleware("browse", BROWSER_TOOLS, run_tokens)]
                ),
                *(
                    []
                    if run_tokens is None or checkout is None
                    else [
                        WikiMiddleware(
                            partial(
                                save_checkout,
                                checkout,
                                wiki,
                                run_tokens.wiki_access,
                                partial(redo_edit, merge_model),
                                PAGE_CHECKS,
                                wiki.commit_message,
                            )
                        )
                    ]
                ),
            ],
            checkpointer=checkpointer(),
            wiki=None if checkout is None else checkout.path,
        )


class SothothContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].family,
        registry.provided["sothoth"].model,
        reasoning_effort=settings.provided.reasoning_effort,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model for sothoth's family and model"""

    merge_model = providers.Factory(
        llm_provider,
        settings.provided.wiki.merge_family,
        settings.provided.wiki.merge_model,
        reasoning_effort=settings.provided.reasoning_effort,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that redoes a run's wiki edit on a page another edit changed on
    the same lines"""

    served = providers.Singleton(
        ServedAgent,
        name="sothoth",
        model_provider=registry.provided["sothoth"].model_provider,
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
        ),
    )
    """sothoth served over AG-UI, built for each run"""
