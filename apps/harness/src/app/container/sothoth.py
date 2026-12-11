from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from functools import partial

from dependency_injector import containers, providers
from langchain.agents.middleware import ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr

from src.agents import Agent, build_agent
from src.agents.sothoth.require_deep_research import require_deep_research
from src.agents.sothoth.tool_scope_middleware import ToolScopeMiddleware
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser, open_lean_proofs
from src.agents.sothoth.untrusted import untrusted_results
from src.app.agui import ServedAgent
from src.clients.llm_providers import llm_provider
from src.clients.mcp_hub import hub_tool_error, load_hub_tools
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    BrowserCommand,
    BrowserServer,
    E2BBrowser,
    McpHubSettings,
    SandboxSettings,
    Settings,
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
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr | None,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds sothoth for one run: a browser that closes with it and needs browse, the
    hub's read-only tools with the run's tokens, offered by skill and untrusted, and,
    with an E2B key, Lean proofs in offline sandboxes that stop with it, by skill"""
    hub_tools = await load_hub_tools(
        hub, run_tokens, BROWSER_TOOLS | {"check_lean_proof"}, [untrusted_results]
    )
    async with (
        open_browser(browser, run_id) as browser_tools,
        (
            nullcontext(None)
            if e2b_api_key is None
            else open_lean_proofs(sandbox, e2b_api_key, run_id)
        ) as lean_proofs,
    ):
        yield build_agent(
            agent,
            model=model(),
            recursion_limit=recursion_limit,
            tools=browser_tools,
            skill_tools=[*hub_tools, *([] if lean_proofs is None else [lean_proofs])],
            middleware=[
                require_deep_research,
                ToolErrorMiddleware(hub_tool_error, tools=hub_tools),
                *(
                    []
                    if run_tokens is None
                    else [ToolScopeMiddleware("browse", BROWSER_TOOLS, run_tokens)]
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
            browser=settings.provided.browser_connection,
            hub=settings.provided.mcp_hub,
            sandbox=settings.provided.sandbox,
            e2b_api_key=settings.provided.e2b_api_key,
        ),
    )
    """sothoth served over AG-UI, built for each run"""
