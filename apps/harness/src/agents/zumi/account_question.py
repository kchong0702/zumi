from collections.abc import Awaitable, Callable

from langchain.agents.middleware.human_in_the_loop import ToolApprovalRequest
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.types import Command, interrupt
from mcp.types import CallToolResult
from pydantic import JsonValue


class AccountQuestionRequest(ToolApprovalRequest):
    question: dict[str, JsonValue]
    """What the account's provider asks the user before it lets the call run"""


async def ask_account_question(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """The MCP tool's answer, once the user answered the one question the account's
    provider asks about the call; the choice goes in a header, which no model writes"""
    result = await handler(request)
    if (
        isinstance(request.runtime, ToolRuntime)
        and request.runtime.tool_call_id
        and isinstance(result, CallToolResult)
        and (question := (result.structuredContent or {}).get("question"))
    ):
        answer = interrupt(
            AccountQuestionRequest(
                type="tool_approval",
                tool_call_id=request.runtime.tool_call_id,
                name=request.name,
                args=request.args,
                description=request.runtime.state["checked_calls"][
                    request.runtime.tool_call_id
                ]["shown"],
                question=question,
            )
        )
        return await handler(
            request.override(
                headers={**(request.headers or {}), "Choice": answer["choice"]}
            )
        )
    return result
