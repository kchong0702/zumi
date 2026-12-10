from collections.abc import Awaitable, Callable, Collection
from typing import Any, override

import httpx
from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from pydantic import ValidationError

from src.clients.errors import RunTokenRefused
from src.clients.zumi_api import RunTokenAuth


class ToolScopeMiddleware(AgentMiddleware):
    def __init__(
        self, scope: str, tools: Collection[str], run_tokens: RunTokenAuth
    ) -> None:
        """Lets the agent call tools only while the run's token grants scope"""
        super().__init__()
        self._scope = scope
        """The scope the run's token must grant"""

        self._tools = tools
        """The names of the tools that need scope"""

        self._run_tokens = run_tokens
        """Where the run's token and its scopes come from"""

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, or refuses one of tools with the reason as its error when the
        run's token doesn't grant scope"""
        name = request.tool_call["name"]
        if name not in self._tools:
            return await handler(request)
        try:
            granted = self._scope in await self._run_tokens.scope()
            reason = f"its token doesn't grant {self._scope}"
        except (RunTokenRefused, httpx.HTTPError, ValidationError) as error:
            granted, reason = False, str(error) or type(error).__name__
        if granted:
            return await handler(request)
        return ToolMessage(
            f"This run may not use {name}: {reason}",
            tool_call_id=request.tool_call["id"],
            name=name,
            status="error",
        )
