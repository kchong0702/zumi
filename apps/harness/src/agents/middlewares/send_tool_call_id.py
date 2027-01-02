from collections.abc import Awaitable, Callable, Collection
from typing import override

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from src.clients.zumi_api import TOOL_CALL_ID


class SendToolCallIdMiddleware(AgentMiddleware):
    def __init__(self, tools: Collection[str]) -> None:
        """Sends the call's id with each call of the MCP tools named in tools"""
        super().__init__()
        self._tools = frozenset(tools)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        """Runs the tool with its call's id as the Idempotency-Key of its MCP
        requests"""
        if request.tool_call["name"] not in self._tools:
            return await handler(request)
        token = TOOL_CALL_ID.set(request.tool_call["id"])
        try:
            return await handler(request)
        finally:
            TOOL_CALL_ID.reset(token)
