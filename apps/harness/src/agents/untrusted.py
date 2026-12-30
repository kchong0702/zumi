from collections.abc import Awaitable, Callable

from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent
from x0_guardrail import untrusted

__all__ = ["untrusted", "untrusted_results"]


async def untrusted_results(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
    mark: str = "untrusted",
) -> CallToolResult | ToolMessage | Command:
    """The MCP tool's answer with each text block inside a tag named after the tool and
    marked mark"""
    result = await handler(request)
    if not isinstance(result, CallToolResult):
        return result
    return result.model_copy(
        update={
            "content": [
                block.model_copy(
                    update={"text": untrusted(request.name, block.text, mark)}
                )
                if isinstance(block, TextContent)
                else block
                for block in result.content
            ]
        }
    )
