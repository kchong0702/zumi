from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial

from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from dependency_injector import containers, providers
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware, ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents import Agent, described
from src.agents.prompt import read_prompt
from src.agents.zumi.async_tasks import AsyncTasksMiddleware, CancelRun, StartRun
from src.agents.zumi.research_mode_middleware import ResearchModeMiddleware
from src.agents.zumi.tools import research_agent_tool
from src.app.agui import ServedAgent
from src.clients.llm_providers import llm_provider
from src.clients.mcp_hub import hub_tool_error, load_hub_tools
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    DeepResearchSettings,
    McpHubSettings,
    Settings,
    SummarizationSettings,
)


@asynccontextmanager
async def open_zumi(
    run_id: str,
    run_tokens: RunTokenAuth | None,
    agent: Agent,
    model: Callable[[], BaseChatModel],
    recursion_limit: int,
    checkpointer: Callable[[], BaseCheckpointSaver],
    open_research_agent: Callable[
        [str, RunTokenAuth | None], AbstractAsyncContextManager[CompiledStateGraph]
    ],
    summarization: SummarizationSettings,
    hub: McpHubSettings,
    engine: AsyncEngine,
    start_run: StartRun,
    cancel_run: CancelRun,
    deep_research: DeepResearchSettings,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds zumi for one run with the research agent hand-off, the hub's read-only
    tools but web_search, and deep research as background tasks"""
    open_research = partial(open_research_agent, run_id, run_tokens)
    own_tools = [research_agent_tool(open_research)]
    tasks = AsyncTasksMiddleware(engine, start_run, cancel_run, deep_research)
    hub_tools = [
        tool
        for tool in await load_hub_tools(
            hub, run_tokens, {tool.name for tool in [*own_tools, *tasks.tools]}
        )
        if tool.name != "web_search"
    ]
    chat_model = model()
    yield create_agent(
        chat_model,
        [
            described(tool, agent.profile.tool_description_overrides)
            for tool in [*own_tools, *hub_tools]
        ],
        system_prompt=read_prompt(agent.system_prompt),
        middleware=[
            SummarizationMiddleware(
                chat_model,
                trigger=("tokens", summarization.trigger_tokens),
                keep=("messages", summarization.keep_messages),
            ),
            PatchToolCallsMiddleware(),
            ToolErrorMiddleware(hub_tool_error, tools=hub_tools),
            ResearchModeMiddleware(open_research, engine, start_run),
            tasks,
        ],
        checkpointer=checkpointer(),
        name=agent.name,
    ).with_config(recursion_limit=recursion_limit)


class ZumiContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    open_research_agent = providers.Dependency()
    """Opens the research agent's graph"""

    engine = providers.Dependency(instance_of=AsyncEngine)
    """The engine on the harness's own tables, which hold deep research tasks' runs"""

    start_run = providers.Dependency()
    """Starts a run as the harness, for a deep research task"""

    cancel_run = providers.Dependency()
    """Cancels a deep research task's run and waits a while for it to end"""

    model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].family,
        registry.provided["zumi"].model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model for zumi's family and model"""

    served = providers.Singleton(
        ServedAgent,
        name="zumi",
        model_provider=registry.provided["zumi"].model_provider,
        open_graph=providers.Factory(
            partial,
            open_zumi,
            agent=registry.provided["zumi"],
            model=model.provider,
            recursion_limit=settings.provided.recursion_limit,
            checkpointer=checkpointer.provider,
            open_research_agent=open_research_agent,
            summarization=settings.provided.summarization,
            hub=settings.provided.mcp_hub,
            engine=engine,
            start_run=start_run,
            cancel_run=cancel_run,
            deep_research=settings.provided.deep_research,
        ),
    )
    """zumi served over AG-UI, built for each run"""
