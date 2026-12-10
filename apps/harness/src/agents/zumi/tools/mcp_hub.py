from collections.abc import Awaitable, Callable, Collection
from datetime import timedelta
from functools import partial

import httpx
import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langchain_mcp_adapters.sessions import StreamableHttpConnection
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.types import Command
from mcp import McpError
from mcp.types import CallToolResult
from pydantic import SecretStr, ValidationError

from src.clients.keycloak import exchange_token
from src.core.config import AuthSettings, McpHubSettings


async def _call_as_caller(
    hub: McpHubSettings,
    auth: AuthSettings,
    client_secret: SecretStr,
    access_token: str,
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """Calls a hub tool with access_token exchanged anew for the hub's audience"""
    token = await exchange_token(
        auth, client_secret, access_token, hub.audience, hub.timeout_s
    )
    return await handler(request.override(headers={"Authorization": f"Bearer {token}"}))


def _reason(error: BaseException) -> str:
    """error's message, or the messages of the errors it groups"""
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_reason(grouped) for grouped in error.exceptions)
    return str(error)


def hub_tool_error(error: Exception, request: ToolCallRequest) -> str:
    """The error a failed hub tool call gives Zumi's model in place of its result"""
    structlog.stdlib.get_logger().warning(
        "the hub failed a tool call", tool=request.tool_call["name"], exc_info=error
    )
    return f"The hub could not run {request.tool_call['name']}: {_reason(error)}"


async def load_hub_tools(
    hub: McpHubSettings,
    auth: AuthSettings,
    client_secret: SecretStr | None,
    access_token: str | None,
    taken: Collection[str],
) -> list[BaseTool]:
    """The hub's read-only tools not named in taken, each called in its own MCP session
    as the caller with access_token; none when the hub can't be reached"""
    if hub.url is None or client_secret is None or access_token is None:
        return []
    tools: list[BaseTool] = []
    try:
        token = await exchange_token(
            auth, client_secret, access_token, hub.audience, hub.timeout_s
        )
        tools = await load_mcp_tools(
            None,
            connection=StreamableHttpConnection(
                transport="streamable_http",
                url=hub.url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=hub.timeout_s,
                sse_read_timeout=hub.timeout_s,
                session_kwargs={
                    "read_timeout_seconds": timedelta(seconds=hub.timeout_s)
                },
            ),
            tool_interceptors=[
                partial(_call_as_caller, hub, auth, client_secret, access_token)
            ],
        )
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
    clashing = [tool.name for tool in tools if tool.name in taken]
    if clashing:
        structlog.stdlib.get_logger().warning(
            "zumi runs without the hub's tools named like its own", tools=clashing
        )
    return [
        tool for tool in tools if tool.name not in withheld and tool.name not in taken
    ]
