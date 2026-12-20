from dependency_injector import containers, providers
from jwt import PyJWKClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents import load_agents
from src.agents.memory import retain_mission
from src.app.container.sothoth import SothothContainer
from src.app.container.zumi import ZumiContainer
from src.app.experiments import Experiments
from src.clients.hindsight import hindsight_memory
from src.clients.llm_providers import llm_provider
from src.clients.zumi_api import zumi_api_client
from src.core.config import get_settings
from src.db import create_engine
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources import (
    PublicTransport,
    ResearchSourceChecker,
    youtube_transcript,
)
from src.infrastructure.stores import create_pool


class Container(containers.DeclarativeContainer):
    settings = providers.Singleton(get_settings)
    """The app's settings"""

    registry = providers.Singleton(load_agents, settings.provided.agents)
    """Every registered agent, by name"""

    engine = providers.Singleton(create_engine, settings.provided.database)
    """The engine on the harness's own tables"""

    sessions = providers.Singleton(async_sessionmaker, engine)
    """Sessions on the harness's own tables"""

    pool = providers.Singleton(create_pool, settings.provided.database)
    """The connection pool LangGraph's checkpointer uses"""

    checkpointer = providers.Singleton(AsyncPostgresSaver, pool)
    """Where agents keep each user's lifelong conversation; made inside the running
    event loop, as AsyncPostgresSaver must be"""

    store = providers.Singleton(AsyncPostgresStore, pool)
    """LangGraph's Postgres store: what each user knows, one item per topic; made
    inside the running event loop"""

    label_model = providers.Factory(
        llm_provider,
        settings.provided.labels.family,
        settings.provided.labels.model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.labels.max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that writes short labels, such as a message's topics"""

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

    zumi_api = providers.Singleton(
        zumi_api_client,
        settings.provided.mcp,
        settings.provided.zumi_api,
        settings.provided.auth,
        settings.provided.client_secret,
    )
    """The Zumi API, which registers runs and issues their run tokens; none without an
    MCP server"""

    sothoth = providers.Container(
        SothothContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        sessions=sessions,
        memory=memory,
        store=store,
        label_model=label_model.provider,
        experiment_slots=experiment_slots,
    )
    """sothoth, the research agent"""

    zumi = providers.Container(
        ZumiContainer,
        settings=settings,
        registry=registry,
        checkpointer=checkpointer,
        memory=memory,
        store=store,
        label_model=label_model.provider,
        open_research_agent=sothoth.served.provided.open_graph,
        sessions=sessions,
    )
    """zumi, the orchestrator"""

    agents = providers.List(zumi.served, sothoth.served)
    """Agents served over AG-UI"""

    research_source_checker = providers.Singleton(
        ResearchSourceChecker,
        sessions=sessions,
        sources=settings.provided.sources,
        settings=settings.provided.source_refresh,
        transport=providers.Singleton(PublicTransport),
        captions=providers.Object(youtube_transcript),
    )
    """What checks whether cited sources still have their newest version's text"""

    experiments = providers.Singleton(
        Experiments,
        sessions=sessions,
        zumi_api=zumi_api,
        wiki=settings.provided.wiki,
        sandbox=settings.provided.sandbox,
        e2b_api_key=settings.provided.e2b_api_key,
        settings=settings.provided.experiments,
        slots=experiment_slots,
        maths=settings.provided.maths,
    )
    """How the experiment endpoints run and file the users' experiments"""
