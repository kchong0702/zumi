from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
import structlog
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.sessions import StreamableHttpConnection, create_session
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp import McpError
from pydantic import SecretStr, ValidationError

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
    exchanged for the hub's audience, and yields its read-only tools; none when the
    hub is not set, there is no caller's token, or the exchange or the hub fails"""
    if hub.url is None or client_secret is None or access_token is None:
        yield []
        return
    session_stack = AsyncExitStack()
    tools: list[BaseTool] = []
    try:
        token = await exchange_token(
            auth, client_secret, access_token, hub.audience, hub.timeout_s
        )
        async with AsyncExitStack() as opening:
            session = await opening.enter_async_context(
                create_session(
                    StreamableHttpConnection(
                        transport="streamable_http",
                        url=hub.url,
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=hub.timeout_s,
                        sse_read_timeout=hub.timeout_s,
                    )
                )
            )
            await session.initialize()
            tools = await load_mcp_tools(session)
            session_stack = opening.pop_all()
    except* (httpx.HTTPError, McpError, ValidationError):
        structlog.stdlib.get_logger().warning(
            "zumi runs without the hub's tools", exc_info=True
        )
    withheld = [
        tool.name for tool in tools if not (tool.metadata or {}).get("readOnlyHint")
    ]
    if withheld:
        structlog.stdlib.get_logger().info(
            "zumi runs without the hub's tools that write", tools=withheld
        )
    async with session_stack:
        yield [tool for tool in tools if tool.name not in withheld]
