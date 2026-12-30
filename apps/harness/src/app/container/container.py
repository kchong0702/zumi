from functools import partial

from agent_runtime import AgentRuntime, RuntimeObservabilitySettings, RuntimeSettings
from agent_runtime.langgraph import RuntimeCheckpointer
from dependency_injector import containers, providers
from jwt import PyJWKClient
from langgraph.store.postgres.aio import AsyncPostgresStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents import load_agents
from src.app.agui.handler import graph_handler
from src.app.container.clients import ClientsContainer
from src.app.container.sothoth import SothothContainer
from src.app.container.zumi import ZumiContainer
from src.clients.llm_providers import llm_provider
from src.core.config import Settings, get_settings
from src.core.runners.runner import Runner
from src.db import create_engine
from src.db.engine import psycopg_url
from src.features.experiments.service import ExperimentService
from src.features.sources.service import SourceService, record_cited_sources
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.message_queues import NatsMessageQueue
from src.infrastructure.sources import (
    PublicTransport,
    youtube_transcript,
)
from src.infrastructure.stores import create_pool
from src.shared.outbox.constants import QUEUE_SUBJECTS
from src.shared.outbox.enums import Subject
from src.shared.outbox.worker import OutboxWorker


def agent_runtime_settings(settings: Settings) -> RuntimeSettings:
    """The agent runtime's settings, on the harness's database and with its telemetry's
    format and exporters"""
    return RuntimeSettings(
        database_url=SecretStr(psycopg_url(settings.database)),
        schema_name=settings.agent_runtime.schema_name,
        observability=RuntimeObservabilitySettings(
            log_format="text"
            if settings.observability.log_format == "console"
            else "json",
            tracing_enabled=settings.observability.tracing_enabled,
            metrics_enabled=settings.observability.metrics_enabled,
            otlp_endpoint=settings.observability.otlp_endpoint,
        ),
        overrides=settings.agent_runtime.overrides,
    )


class Container(containers.DeclarativeContainer):
    settings = providers.Singleton(get_settings)
    """The app's settings"""

    registry = providers.Singleton(
        load_agents, settings.provided.agents, settings.provided.models
    )
    """Every registered agent, by name"""

    engine = providers.Singleton(create_engine, settings.provided.database)
    """The engine on the harness's own tables"""

    sessions = providers.Singleton(async_sessionmaker, engine)
    """Sessions on the harness's own tables"""

    runtime_settings = providers.Singleton(agent_runtime_settings, settings)
    """The agent runtime's settings"""

    runtime = providers.Dependency(instance_of=AgentRuntime)
    """The agent runtime, which queues, leases and streams the agents' runs and keeps
    their checkpoints; the app's lifespan starts it in its own task, which the runtime
    cancels when it dies, and provides it"""

    pool = providers.Singleton(create_pool, settings.provided.database)
    """The connection pool LangGraph's store uses"""

    checkpointer = providers.Singleton(RuntimeCheckpointer, runtime)
    """Where agents keep each user's lifelong conversation, in the agent runtime; made
    inside the running event loop, as RuntimeCheckpointer must be"""

    store = providers.Singleton(AsyncPostgresStore, pool)
    """LangGraph's Postgres store: what each user knows, one item per topic, each
    user's preferences and approval choices; made inside the running event loop"""

    label_model = providers.Factory(
        llm_provider,
        settings.provided.labels.model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.labels.reasoning_effort,
        max_tokens=settings.provided.labels.max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that writes short labels, such as a message's topics"""

    named_model = providers.Factory(
        partial,
        llm_provider,
        models=settings.provided.models,
        gateway=settings.provided.model_gateway,
        max_retries=0,
    )
    """Makes a new chat model by its exact name, such as an agent's fallback"""

    classifier_model = providers.Factory(
        llm_provider,
        settings.provided.model_router.classifier_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.model_router.classifier_reasoning_effort,
        max_tokens=settings.provided.model_router.classifier_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that picks the model an agent runs on for a run"""

    jwks = providers.Singleton(PyJWKClient, settings.provided.auth.jwks_url)
    """The realm's signing keys, fetched once and again only for an unknown key or
    every five minutes"""

    clients = providers.Container(
        ClientsContainer, settings=settings, sessions=sessions
    )
    """Clients of the services outside the harness"""

    experiment_slots = providers.Singleton(
        ExperimentSlots, settings.provided.experiments
    )
    """The experiments this process runs, by who runs them"""

    message_queue = providers.Singleton(NatsMessageQueue, settings.provided.nats)
    """Where the outbox's messages to other services go"""

    relay = providers.Singleton(
        OutboxWorker,
        sessions,
        QUEUE_SUBJECTS,
        message_queue.provided.send,
        heartbeat_s=settings.provided.runs.heartbeat_s,
        dead_after_s=settings.provided.runs.dead_after_s,
        look_s=settings.provided.nats.relay_s,
        retry_s=settings.provided.nats.relay_s,
    )
    """Sends the outbox's messages to other services through the message queue"""

    runner = providers.Singleton(
        Runner,
        sessions=sessions,
        runtime=runtime,
        registry=clients.zumi_api,
        relay=relay,
        database=settings.provided.database,
        settings=settings.provided.runs,
        on_end=providers.Factory(
            partial,
            record_cited_sources,
            settings.provided.source_refresh.first_check_days,
        ),
    )
    """What keeps the agents' runs, handles their ends and wakes threads"""

    wakes = providers.Singleton(
        OutboxWorker,
        sessions,
        (Subject.threads_wake,),
        runner.provided.wake,
        heartbeat_s=settings.provided.runs.heartbeat_s,
        dead_after_s=settings.provided.runs.dead_after_s,
        look_s=settings.provided.runs.poll_s,
        retry_s=settings.provided.runs.wake_retry_s,
    )
    """Wakes the threads whose task runs ended"""

    sothoth = providers.Container(
        SothothContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        sessions=sessions,
        memory=clients.memory,
        store=store,
        label_model=label_model.provider,
        named_model=named_model,
        classifier_model=classifier_model.provider,
        experiment_slots=experiment_slots,
    )
    """sothoth, the research agent"""

    zumi = providers.Container(
        ZumiContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        memory=clients.memory,
        store=store,
        label_model=label_model.provider,
        named_model=named_model,
        classifier_model=classifier_model.provider,
        open_research_agent=sothoth.agent_executable.provided.open_graph,
        sessions=sessions,
        runner=runner.provider,
    )
    """zumi, the orchestrator"""

    executables = providers.List(zumi.agent_executable, sothoth.agent_executable)
    """Agents served over AG-UI; add an agent's container above and its Executable
    provider here"""

    graph_handlers = providers.Callable(
        lambda executables, *handled: {
            served.name: graph_handler(served, *handled) for served in executables
        },
        executables,
        runner,
        sessions,
        clients.zumi_api,
        settings.provided.spend,
    )
    """The handler of each agent's graph, by its name"""

    source_service = providers.Singleton(
        SourceService,
        sessions=sessions,
        sources=settings.provided.sources,
        settings=settings.provided.source_refresh,
        transport=providers.Singleton(PublicTransport),
        captions=providers.Object(youtube_transcript),
    )
    """What checks whether cited sources still have their newest version's text"""

    experiments = providers.Singleton(
        ExperimentService,
        sessions=sessions,
        zumi_api=clients.zumi_api,
        wiki=settings.provided.wiki,
        sandbox=settings.provided.sandbox,
        e2b_api_key=settings.provided.e2b_api_key,
        settings=settings.provided.experiments,
        spend=settings.provided.spend,
        slots=experiment_slots,
        maths=settings.provided.maths,
    )
    """How the experiment endpoints run and file the users' experiments"""
