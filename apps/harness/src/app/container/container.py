from dependency_injector import containers, providers
from jwt import PyJWKClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore

from src.agents import load_agents
from src.agents.memory import retain_mission
from src.app.agui import Runner
from src.app.container.sothoth import SothothContainer
from src.app.container.zumi import ZumiContainer
from src.app.experiments import Experiments
from src.clients.hindsight import hindsight_memory
from src.clients.llm_providers import llm_provider
from src.clients.zumi_api import zumi_api_client
from src.core.config import get_settings
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.persistence import create_engine, create_pool
from src.infrastructure.sources import (
    PublicTransport,
    ResearchSourceChecker,
    youtube_transcript,
)


class Container(containers.DeclarativeContainer):
    __self__ = providers.Self()

    settings = providers.Singleton(get_settings)
    """The app's settings"""

    registry = providers.Singleton(load_agents, settings.provided.agents)
    """Every registered agent, by name"""

    engine = providers.Singleton(
        create_engine,
        settings.provided.database,
        settings.provided.database.pool_size,
    )
    """The engine on the harness's own tables"""

    upkeep_engine = providers.Singleton(
        create_engine,
        settings.provided.database,
        settings.provided.database.upkeep_pool_size,
    )
    """The engine that marks runs alive, sweeps, relays the outbox and hands runs over,
    apart from the one requests and workers use"""

    pool = providers.Singleton(create_pool, settings.provided.database)
    """The connection pool LangGraph's checkpointer uses"""

    checkpointer = providers.Singleton(AsyncPostgresSaver, pool)
    """Where agents keep each user's lifelong conversation; made inside the running
    event loop, as AsyncPostgresSaver must be"""

    learner_store = providers.Singleton(AsyncPostgresStore, pool)
    """Where the learner model keeps what each user knows, one item per topic; made
    inside the running event loop"""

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
        engine=engine,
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
        lambda container, *run: container.runner().cancel_and_wait(
            *run, container.settings().runs.cancel_wait_s
        ),
        __self__,
    )
    """Cancels a task's run on the runner and waits up to [runs] cancel_wait_s for it
    to end"""

    zumi = providers.Container(
        ZumiContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        memory=memory,
        learner_store=learner_store,
        topic_model=topic_model.provider,
        open_research_agent=sothoth.served.provided.open_graph,
        engine=engine,
        start_run=start_run.provider,
        cancel_run=cancel_run.provider,
    )
    """zumi, the orchestrator"""

    agents = providers.List(zumi.served, sothoth.served)
    """Agents served over AG-UI"""

    zumi_api = providers.Singleton(
        zumi_api_client,
        settings.provided.mcp_hub,
        settings.provided.zumi_api,
        settings.provided.auth,
        settings.provided.client_secret,
    )
    """The Zumi API, which registers runs and issues their run tokens; none without an
    MCP hub"""

    research_source_checker = providers.Singleton(
        ResearchSourceChecker,
        engine=engine,
        sources=settings.provided.sources,
        settings=settings.provided.source_refresh,
        transport=providers.Singleton(PublicTransport),
        captions=providers.Object(youtube_transcript),
    )
    """What checks whether cited sources still have their newest version's text"""

    runner = providers.Singleton(
        Runner,
        engine=engine,
        upkeep=upkeep_engine,
        database=settings.provided.database,
        settings=settings.provided.runs,
        deep_research=settings.provided.deep_research,
        registration=settings.provided.zumi_api,
        nats=settings.provided.nats,
        research=settings.provided.research,
        source_refresh=settings.provided.source_refresh,
        checker=research_source_checker,
        agents=agents,
        zumi_api=zumi_api,
    )
    """What works on the agents' runs and the scheduled jobs in this process and takes
    over stopped runs"""

    experiments = providers.Singleton(
        Experiments,
        engine=engine,
        zumi_api=zumi_api,
        wiki=settings.provided.wiki,
        sandbox=settings.provided.sandbox,
        e2b_api_key=settings.provided.e2b_api_key,
        settings=settings.provided.experiments,
        slots=experiment_slots,
        maths=settings.provided.maths,
    )
    """How the experiment endpoints run and file the users' experiments"""
