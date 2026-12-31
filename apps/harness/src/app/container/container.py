from dependency_injector import containers, providers
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore

from src.agents import load_agents
from src.core.config import get_settings
from src.db import create_engine
from src.infrastructure.stores import create_pool


class Container(containers.DeclarativeContainer):
    settings = providers.Singleton(get_settings)
    """The app's settings"""

    registry = providers.Singleton(
        load_agents, settings.provided.agents, settings.provided.models
    )
    """Every registered agent, by name"""

    engine = providers.Singleton(create_engine, settings.provided.database)
    """The engine on the harness's own tables"""

    pool = providers.Singleton(create_pool, settings.provided.database)
    """The connection pool LangGraph's checkpointer uses"""

    checkpointer = providers.Singleton(AsyncPostgresSaver, pool)
    """Where agents keep each user's lifelong conversation; made inside the running
    event loop, as AsyncPostgresSaver must be"""

    store = providers.Singleton(AsyncPostgresStore, pool)
    """LangGraph's Postgres store: what each user knows, one item per topic; made
    inside the running event loop"""

    executables = providers.List()
    """Agents served over AG-UI; add an agent's container above and its Executable
    provider here"""
