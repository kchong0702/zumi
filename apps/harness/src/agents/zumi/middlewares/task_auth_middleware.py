from collections.abc import Awaitable, Callable, Collection
from typing import Any, override
from uuid import UUID

from deepagents.middleware.async_subagents import AsyncSubAgent
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command

from src.clients.errors import RunTokenRefused, RunTokenUnavailable
from src.clients.zumi_api import RunTokenAuth


class TaskAuthMiddleware(AgentMiddleware):
    def __init__(
        self,
        task_agent: AsyncSubAgent,
        run_tokens: RunTokenAuth,
        run_id: UUID,
        tools: Collection[str],
    ) -> None:
        """Sends task_agent's calls with run_id and the run's latest token, before each
        check of its tasks and each call of the task tools"""
        super().__init__()
        self._task_agent = task_agent
        self._run_tokens = run_tokens
        self._run_id = run_id
        self._tools = frozenset(tools)

    async def _sign(self) -> None:
        """Puts the run's id and latest token, none when refused, in the headers"""
        try:
            token = await self._run_tokens.access_token()
        except (RunTokenRefused, RunTokenUnavailable):
            token = None
        self._task_agent["headers"] = {
            "Run-Id": str(self._run_id),
            **({} if token is None else {"Authorization": f"Bearer {token}"}),
        }

    @override
    async def abefore_agent(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Signs the check of the tasks as the run starts"""
        await self._sign()

    @override
    async def abefore_model(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Signs the check of the tasks before each model call"""
        await self._sign()

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        """Signs each call of a task tool"""
        if request.tool_call["name"] in self._tools:
            await self._sign()
        return await handler(request)
