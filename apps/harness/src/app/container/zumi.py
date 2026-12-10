from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial

from dependency_injector import containers, providers
from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr

from src.agents import Agent, build_agent
from src.agents.zumi.research_mode_middleware import ResearchModeMiddleware
from src.agents.zumi.tools import (
    OpenResearchAgent,
    open_mcp_hub,
    research_agent_tool,
)
from src.app.agui import ServedAgent
from src.clients.llm_providers import llm_provider
from src.core.config import (
    AuthSettings,
    McpHubSettings,
    Settings,
    SummarizationSettings,
)


@asynccontextmanager
async def open_zumi(
    access_token: str | None,
    agent: Agent,
    model: Callable[[], BaseChatModel],
    recursion_limit: int,
    checkpointer: Callable[[], BaseCheckpointSaver],
    open_research_agent: OpenResearchAgent,
    summarization: SummarizationSettings,
    hub: McpHubSettings,
    auth: AuthSettings,
    client_secret: SecretStr | None,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds zumi for one run on a new chat model with checkpointer's current saver,
    the hand-off to the research agent and the hub's tools as the caller with
    access_token, whose session closes when the run ends"""
    async with open_mcp_hub(hub, auth, client_secret, access_token) as hub_tools:
        chat_model = model()
        yield build_agent(
            agent,
            model=chat_model,
            recursion_limit=recursion_limit,
            tools=[research_agent_tool(open_research_agent), *hub_tools],
            middleware=[
                ResearchModeMiddleware(open_research_agent),
                SummarizationMiddleware(
                    chat_model,
                    trigger=("tokens", summarization.trigger_tokens),
                    keep=("messages", summarization.keep_messages),
                ),
            ],
            interrupt_on={
                tool.name: True
                for tool in hub_tools
                if not (tool.metadata or {}).get("readOnlyHint")
            },
            checkpointer=checkpointer(),
        )


class ZumiContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    open_research_agent = providers.Dependency()
    """Opens the research agent's graph, which zumi hands research to"""

    model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].family,
        registry.provided["zumi"].model,
        reasoning_effort=settings.provided.reasoning_effort,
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
            auth=settings.provided.auth,
            client_secret=settings.provided.client_secret,
        ),
    )
    """zumi served over AG-UI, built for each run"""
