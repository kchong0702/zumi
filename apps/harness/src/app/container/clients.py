from dependency_injector import containers, providers

from src.agents.memory import retain_mission
from src.clients.hindsight import hindsight_memory
from src.clients.zumi_api import zumi_api_client
from src.core.config import Settings


class ClientsContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    memory = providers.Singleton(
        hindsight_memory,
        settings.provided.memory,
        retain_mission=providers.Callable(retain_mission),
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
