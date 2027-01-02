from collections.abc import Awaitable, Callable, Collection
from typing import Any, override

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command


class ToolScopeMiddleware(AgentMiddleware):
    def __init__(
        self,
        scope: str,
        tools: Collection[str],
        scopes: Callable[[], Awaitable[Collection[str]]],
        refused_on: tuple[type[Exception], ...] = (),
    ) -> None:
        """Lets the agent call tools only while scopes grants scope, refusing them with
        the error's text when scopes raises one of refused_on"""
        super().__init__()
        self._scope = scope
        """The scope the tools need"""

        self._tools = tools
        """The names of the tools that need scope"""

        self._scopes = scopes
        """The scopes granted now"""

        self._refused_on = refused_on
        """The errors of scopes that refuse the tools"""

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, or refuses one of tools with the reason as its error when
        scope isn't granted"""
        name = request.tool_call["name"]
        if name not in self._tools:
            return await handler(request)
        try:
            granted = self._scope in await self._scopes()
            reason = f"its token doesn't grant {self._scope}"
        except self._refused_on as error:
            granted, reason = False, str(error)
        if granted:
            return await handler(request)
        return ToolMessage(
            f"This run may not use {name}: {reason}",
            tool_call_id=request.tool_call["id"],
            name=name,
            status="error",
        )
