from functools import partial

from agent_runtime.langgraph import SteerMiddleware
from dependency_injector import containers, providers

from src.agents.enums import Mode
from src.agents.middlewares import model_call_middleware, model_router_middleware
from src.agents.zumi.agent import Models
from src.agents.zumi.graph import make_graph
from src.app.agui import Executable, steered_messages
from src.clients.llm_providers import llm_provider
from src.core.config import Settings
from src.features.threads.enums import ThreadKind


class ZumiContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    named_model = providers.Dependency()
    """Makes a new chat model by its exact name, such as an agent's fallback"""

    classifier_model = providers.Dependency()
    """Makes the chat model that picks the model an agent runs on for a run"""

    open_research_agent = providers.Dependency()
    """Opens the research agent's graph"""

    model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["zumi"].reasoning_effort,
        max_tokens=registry.provided["zumi"].max_tokens,
        gateway=settings.provided.model_gateway,
        max_retries=0,
    )
    """A new chat model for zumi's model"""

    summarization_model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["zumi"].reasoning_effort,
        max_tokens=registry.provided["zumi"].max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model for zumi's model that summarizes its
    conversation"""

    model_router = providers.Factory(
        model_router_middleware,
        registry.provided["zumi"],
        named_model,
        settings.provided.model_router,
        classifier_model,
        settings.provided.models,
    )
    """New middleware that picks the model zumi runs on for a run, none while
    [model_router] is off"""

    model_middleware = providers.Factory(
        model_call_middleware,
        registry.provided["zumi"],
        named_model,
        settings.provided.model_retry,
    )
    """New middleware that zumi's model calls go through"""

    check_model = providers.Factory(
        llm_provider,
        settings.provided.approvals.check_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.approvals.check_reasoning_effort,
        max_tokens=settings.provided.approvals.check_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that judges Zumi's actions before they run"""

    agent_executable = providers.Singleton(
        Executable,
        name="zumi",
        model_provider=registry.provided["zumi"].model_provider,
        thread_kinds=frozenset({ThreadKind.general}),
        shared_state={"notes": "saved_notes"},
        answer_name="research-agent",
        forced_tools={
            Mode.research: "ask_research_agent",
            Mode.deep_research: "start_async_task",
        },
        open_graph=providers.Factory(
            partial,
            make_graph,
            agent=registry.provided["zumi"],
            settings=settings,
            models=providers.Factory(
                Models,
                main=model.provider,
                summarization=summarization_model.provider,
                router=model_router.provider,
                calls=model_middleware.provider,
                check=check_model.provider,
            ),
            open_research_agent=open_research_agent,
            steer=providers.Factory(SteerMiddleware, steered_messages),
            checkpointer=checkpointer.provider,
        ),
    )
    """zumi served over AG-UI, built for each run"""
