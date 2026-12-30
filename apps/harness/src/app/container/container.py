from functools import partial

from agent_runtime import RuntimeObservabilitySettings, RuntimeSettings
from dependency_injector import containers, providers
from jwt import PyJWKClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents import load_agents
from src.agents.memory import retain_mission
from src.app.agui import Runner
from src.app.container.sothoth import SothothContainer
from src.app.container.zumi import ZumiContainer
from src.app.experiments import Experiments
from src.clients.hindsight import hindsight_memory
from src.clients.llm_providers import llm_provider
from src.clients.zumi_api import zumi_api_client
from src.core.config import Settings, get_settings
from src.db import create_engine
from src.db.engine import psycopg_url
from src.features.runs.repository import get_last_memory_call
from src.features.runs.usage import save_memory
from src.infrastructure.event_streams.run_event_stream import PostgresRunEventStream
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.message_queues import NatsMessageQueue
from src.infrastructure.sources import (
    PublicTransport,
    ResearchSourceChecker,
    record_cited_sources,
    youtube_transcript,
)
from src.infrastructure.stores import create_pool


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
    __self__ = providers.Self()

    settings = providers.Singleton(get_settings)
    """The app's settings"""

    registry = providers.Singleton(load_agents, settings.provided.agents)
    """Every registered agent, by name"""

    engine = providers.Singleton(create_engine, settings.provided.database)
    """The engine on the harness's own tables"""

    sessions = providers.Singleton(async_sessionmaker, engine)
    """Sessions on the harness's own tables"""

    runtime_settings = providers.Singleton(agent_runtime_settings, settings)
    """The agent runtime's settings"""

    event_stream = providers.Singleton(
        PostgresRunEventStream,
        sessions=sessions,
        database=settings.provided.database,
        settings=settings.provided.runs,
    )
    """Where runs' events are recorded and read"""

    pool = providers.Singleton(create_pool, settings.provided.database)
    """The connection pool LangGraph's checkpointer uses"""

    checkpointer = providers.Singleton(AsyncPostgresSaver, pool)
    """Where agents keep each user's lifelong conversation; made inside the running
    event loop, as AsyncPostgresSaver must be"""

    learner_store = providers.Singleton(AsyncPostgresStore, pool)
    """Where the learner model keeps what each user knows, one item per topic, and each
    user's preferences are kept; made inside the running event loop"""

    topic_model = providers.Factory(
        llm_provider,
        settings.provided.learner.tag_family,
        settings.provided.learner.tag_model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.learner.tag_max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that names the topics of a user's message"""

    jwks = providers.Singleton(PyJWKClient, settings.provided.auth.jwks_url)
    """The realm's signing keys, fetched once and again only for an unknown key or
    every five minutes"""

    memory = providers.Singleton(
        hindsight_memory,
        settings.provided.memory,
        retain_mission=providers.Callable(retain_mission),
        last_saved=providers.Callable(partial, get_last_memory_call, sessions),
        save=providers.Callable(
            partial, save_memory, sessions, settings.provided.spend
        ),
    )
    """Hindsight, which keeps what users say about themselves; none when it is not
    set"""

    experiment_slots = providers.Singleton(
        ExperimentSlots, settings.provided.experiments
    )
    """The experiments this process runs, by who runs them"""

    sothoth = providers.Container(
        SothothContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        sessions=sessions,
        event_stream=event_stream,
        memory=memory,
        learner_store=learner_store,
        topic_model=topic_model.provider,
        experiment_slots=experiment_slots,
    )
    """sothoth, the research agent"""

    start_run = providers.Callable(
        lambda container, *run: container.runner().start_task(*run), __self__
    )
    """Starts a run as the harness on the runner, which is made after the agents it
    serves"""

    cancel_run = providers.Callable(
        lambda container, *run: container.runner().cancel_task(
            *run, container.settings().runs.cancel_wait_s
        ),
        __self__,
    )
    """Cancels a task's queued runs and its run on the runner and waits up to [runs]
    cancel_wait_s for it to end"""

    zumi = providers.Container(
        ZumiContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        memory=memory,
        learner_store=learner_store,
        topic_model=topic_model.provider,
        open_research_agent=sothoth.served.provided.open_graph,
        sessions=sessions,
        event_stream=event_stream,
        start_run=start_run.provider,
        cancel_run=cancel_run.provider,
    )
    """zumi, the orchestrator"""

    agents = providers.List(zumi.served, sothoth.served)
    """Agents served over AG-UI"""

    zumi_api = providers.Singleton(
        zumi_api_client,
        settings.provided.mcp,
        settings.provided.zumi_api,
        settings.provided.auth,
        settings.provided.client_secret,
    )
    """The Zumi API, which registers runs and issues their run tokens; none without an
    MCP server"""

    research_source_checker = providers.Singleton(
        ResearchSourceChecker,
        sessions=sessions,
        sources=settings.provided.sources,
        settings=settings.provided.source_refresh,
        transport=providers.Singleton(PublicTransport),
        captions=providers.Object(youtube_transcript),
    )
    """What checks whether cited sources still have their newest version's text"""

    runner = providers.Singleton(
        Runner,
        sessions=sessions,
        event_stream=event_stream,
        message_queue=providers.Singleton(NatsMessageQueue, settings.provided.nats),
        settings=settings.provided.runs,
        spend=settings.provided.spend,
        deep_research=settings.provided.deep_research,
        registering_timeout_s=settings.provided.zumi_api.registering_timeout_s,
        relay_s=settings.provided.nats.relay_s,
        approval_expires_after=settings.provided.approvals.expires_after,
        agents=agents,
        registry=zumi_api,
        on_end=providers.Factory(
            partial,
            record_cited_sources,
            settings.provided.source_refresh.first_check_days,
        ),
    )
    """What works on the agents' runs in this process and takes over stopped runs"""

    experiments = providers.Singleton(
        Experiments,
        sessions=sessions,
        zumi_api=zumi_api,
        wiki=settings.provided.wiki,
        sandbox=settings.provided.sandbox,
        e2b_api_key=settings.provided.e2b_api_key,
        settings=settings.provided.experiments,
        spend=settings.provided.spend,
        slots=experiment_slots,
        maths=settings.provided.maths,
    )
    """How the experiment endpoints run and file the users' experiments"""
