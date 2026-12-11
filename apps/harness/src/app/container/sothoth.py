from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from uuid import UUID

from dependency_injector import containers, providers
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from src.agents import Agent, build_agent
from src.agents.memory import (
    MemoryRecallMiddleware,
    MemoryRetainMiddleware,
    MemoryStore,
)
from src.agents.sothoth.require_deep_research import require_deep_research
from src.agents.sothoth.tool_scope_middleware import ToolScopeMiddleware
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser
from src.agents.sothoth.untrusted import untrusted_results
from src.app.agui import ServedAgent
from src.clients.llm_providers import llm_provider
from src.clients.mcp_hub import hub_tool_error, load_hub_tools
from src.clients.zumi_api import RunTokenAuth
from src.core.config import BrowserCommand, BrowserServer, McpHubSettings, Settings


@asynccontextmanager
async def open_sothoth(
    run_tokens: RunTokenAuth | None,
    user_id: UUID,
    agent: Agent,
    model: Callable[[], BaseChatModel],
    recursion_limit: int,
    checkpointer: Callable[[], BaseCheckpointSaver],
    browser: BrowserCommand | BrowserServer,
    hub: McpHubSettings,
    memory: MemoryStore | None,
    retains: bool = True,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds sothoth for one run of user_id: a browser that closes with it and needs
    browse, the hub's read-only tools with the run's tokens, offered by skill and
    untrusted, and the user's memories that match the question, kept from the turn
    only when it retains"""
    hub_tools = await load_hub_tools(
        hub, run_tokens, BROWSER_TOOLS, [untrusted_results]
    )
    async with open_browser(browser) as browser_tools:
        yield build_agent(
            agent,
            model=model(),
            recursion_limit=recursion_limit,
            tools=browser_tools,
            skill_tools=hub_tools,
            middleware=[
                require_deep_research,
                ToolErrorMiddleware(hub_tool_error, tools=hub_tools),
                *(
                    []
                    if run_tokens is None
                    else [ToolScopeMiddleware("browse", BROWSER_TOOLS, run_tokens)]
                ),
                *([] if memory is None else [MemoryRecallMiddleware(memory, user_id)]),
                *(
                    [MemoryRetainMiddleware(memory, user_id)]
                    if memory is not None and retains
                    else []
                ),
            ],
            checkpointer=checkpointer(),
        )


class SothothContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    memory = providers.Dependency()
    """Where the agent recalls and keeps what the user says about themselves"""

    model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].family,
        registry.provided["sothoth"].model,
        reasoning_effort=settings.provided.reasoning_effort,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model for sothoth's family and model"""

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
            browser=settings.provided.browser,
            hub=settings.provided.mcp_hub,
            memory=memory,
        ),
    )
    """sothoth served over AG-UI, built for each run"""
