from collections.abc import Awaitable, Callable, Collection, Sequence
from datetime import timedelta

import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.interceptors import MCPToolCallRequest, ToolCallInterceptor
from langchain_mcp_adapters.sessions import StreamableHttpConnection
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.types import Command
from mcp.types import CallToolResult
from pydantic import SecretStr

from src.clients.keycloak import exchange_token
from src.core.config import AuthSettings, McpHubSettings


def _reason(error: BaseException) -> str:
    """error's message, or the messages of the errors it groups"""
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_reason(grouped) for grouped in error.exceptions)
    return str(error) or type(error).__name__


def hub_tool_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs a failed hub tool call and returns its error text, naming the tool"""
    structlog.stdlib.get_logger().warning(
        "the hub failed a tool call", tool=request.tool_call["name"], exc_info=error
    )
    return f"The hub could not run {request.tool_call['name']}: {_reason(error)}"


async def _send_tool_call_id(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """Calls the tool with its LangChain tool call id as the Idempotency-Key header"""
    if isinstance(request.runtime, ToolRuntime) and request.runtime.tool_call_id:
        request = request.override(
            headers={"Idempotency-Key": request.runtime.tool_call_id}
        )
    return await handler(request)


async def load_hub_tools(
    hub: McpHubSettings,
    auth: AuthSettings,
    client_secret: SecretStr | None,
    access_token: str | None,
    taken: Collection[str],
    interceptors: Sequence[ToolCallInterceptor] = (),
) -> list[BaseTool]:
    """The hub's read-only tools not named in taken, called through interceptors as
    the caller with access_token; none when the hub or the caller's token is missing"""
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
            tool_interceptors=[_send_tool_call_id, *interceptors],
        )
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the hub's tools", exc_info=True
        )
    withheld = [
        tool.name for tool in tools if not (tool.metadata or {}).get("readOnlyHint")
    ]
    if withheld:
        structlog.stdlib.get_logger().info(
            "the agent runs without the hub's tools that write", tools=withheld
        )
    clashing = [tool.name for tool in tools if tool.name in taken]
    if clashing:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the hub's tools named like its own", tools=clashing
        )
    return [
        tool for tool in tools if tool.name not in withheld and tool.name not in taken
    ]
