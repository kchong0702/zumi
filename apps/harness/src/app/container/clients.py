from functools import partial

from dependency_injector import containers, providers
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents.memory import retain_mission
from src.clients.hindsight import hindsight_memory
from src.clients.zumi_api import zumi_api_client
from src.core.config import Settings
from src.features.runs.repository import get_last_memory_call
from src.features.runs.usage import save_memory


class ClientsContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    sessions = providers.Dependency(instance_of=async_sessionmaker)
    """Sessions on the harness's own tables"""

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

    zumi_api = providers.Singleton(
        zumi_api_client,
        settings.provided.mcp,
        settings.provided.zumi_api,
        settings.provided.auth,
        settings.provided.client_secret,
    )
    """The Zumi API, which registers runs and issues their run tokens; none without an
    MCP server"""
