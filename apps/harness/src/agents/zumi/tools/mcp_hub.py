from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.sessions import StreamableHttpConnection, create_session
from langchain_mcp_adapters.tools import load_mcp_tools
from pydantic import SecretStr

from src.clients.keycloak import exchange_token
from src.core.config import AuthSettings, McpHubSettings


@asynccontextmanager
async def open_mcp_hub(
    hub: McpHubSettings,
    auth: AuthSettings,
    client_secret: SecretStr | None,
    access_token: str | None,
) -> AsyncIterator[list[BaseTool]]:
    """Opens an MCP session on the hub as the caller, with their access_token
    exchanged for the hub's audience, and yields its tools; none when the hub is not
    set or there is no caller's token"""
    if hub.url is None or client_secret is None or access_token is None:
        yield []
        return
    token = await exchange_token(
        auth, client_secret, access_token, hub.audience, hub.timeout_s
    )
    async with create_session(
        StreamableHttpConnection(
            transport="streamable_http",
            url=hub.url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=hub.timeout_s,
        )
    ) as session:
        await session.initialize()
        yield await load_mcp_tools(session)
