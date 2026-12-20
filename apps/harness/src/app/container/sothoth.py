from functools import partial

from agent_runtime.langgraph import SteerMiddleware
from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents.enums import Mode
from src.agents.middlewares import model_call_middleware, model_router_middleware
from src.agents.sothoth.agent import Models
from src.agents.sothoth.checks.repairs import REPAIR
from src.agents.sothoth.graph import make_graph
from src.app.agui import Executable, steered_messages
from src.clients.llm_providers import llm_provider
from src.core.config import Settings
from src.features.threads.enums import ThreadKind
from src.infrastructure.experiments import ExperimentSlots


class SothothContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    sessions = providers.Dependency(instance_of=async_sessionmaker)
    """Sessions on the harness's own tables, which hold the sources ledger"""

    label_model = providers.Dependency()
    """Makes the chat model that writes short labels, such as a message's topics"""

    named_model = providers.Dependency()
    """Makes a new chat model by its exact name, such as an agent's fallback"""

    classifier_model = providers.Dependency()
    """Makes the chat model that picks the model an agent runs on for a run"""

    mark_model = providers.Factory(
        llm_provider,
        settings.provided.quiz.mark_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.quiz.mark_reasoning_effort,
        max_tokens=settings.provided.quiz.mark_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that marks an open quiz answer against its reference"""

    experiment_slots = providers.Dependency(instance_of=ExperimentSlots)
    """The experiments this process runs, by who runs them"""

    model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["sothoth"].reasoning_effort,
        max_tokens=registry.provided["sothoth"].max_tokens,
        gateway=settings.provided.model_gateway,
        max_retries=0,
    )
    """A new chat model for sothoth's model"""

    summarization_model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["sothoth"].reasoning_effort,
        max_tokens=registry.provided["sothoth"].max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model for sothoth's model that summarizes its
    conversation"""

    model_router = providers.Factory(
        model_router_middleware,
        registry.provided["sothoth"],
        named_model,
        settings.provided.model_router,
        classifier_model,
        settings.provided.models,
        REPAIR,
    )
    """New middleware that picks the model sothoth runs on for a run from the user's
    message, never a repair, none while [model_router] is off"""

    model_middleware = providers.Factory(
        model_call_middleware,
        registry.provided["sothoth"],
        named_model,
        settings.provided.model_retry,
    )
    """New middleware that sothoth's and its subagents' model calls go through"""

    support_model = providers.Factory(
        llm_provider,
        settings.provided.citations.support_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.citations.support_reasoning_effort,
        max_tokens=settings.provided.citations.support_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that checks whether the source lines a claim cites support
    it"""

    note_model = providers.Factory(
        llm_provider,
        settings.provided.sources.note_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.sources.note_reasoning_effort,
        max_tokens=settings.provided.sources.note_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that notes a page of a long source"""

    diagrams_model = providers.Factory(
        llm_provider,
        settings.provided.diagrams.model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.diagrams.reasoning_effort,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model the diagrammer draws on"""

    writer_model = providers.Factory(
        llm_provider,
        settings.provided.wiki.writer_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.wiki.writer_reasoning_effort,
        max_tokens=settings.provided.wiki.writer_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that writes a section of a note from the lines its plan gives
    it"""

    agent_executable = providers.Singleton(
        Executable,
        name="sothoth",
        model_provider=registry.provided["sothoth"].model_provider,
        thread_kinds=frozenset(
            {ThreadKind.note, ThreadKind.research, ThreadKind.background}
        ),
        shared_state={"notes": "saved_notes", "todos": "todos"},
        answer_name="sothoth",
        forced_tools={Mode.deep_research: "write_research_plan"},
        open_graph=providers.Factory(
            partial,
            make_graph,
            agent=registry.provided["sothoth"],
            settings=settings,
            models=providers.Factory(
                Models,
                main=model.provider,
                summarization=summarization_model.provider,
                router=model_router.provider,
                calls=model_middleware.provider,
                support=support_model.provider,
                note=note_model.provider,
                writer=writer_model.provider,
                label=label_model,
                mark=mark_model.provider,
                diagrams=diagrams_model.provider,
            ),
            sessions=sessions,
            slots=experiment_slots,
            steer=providers.Factory(SteerMiddleware, steered_messages),
            checkpointer=checkpointer.provider,
        ),
    )
    """sothoth served over AG-UI, built for each run"""
