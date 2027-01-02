from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage, HumanMessage, get_notification_metadata
from pydantic import BaseModel, ConfigDict


class ForceToolContext(BaseModel):
    model_config = ConfigDict(frozen=True, use_attribute_docstrings=True)

    force_tool: str | None = None
    """The tool the turn's first model call must call, none to leave the model free"""


class ForceToolCallMiddleware(AgentMiddleware[AgentState, ForceToolContext]):
    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ForceToolContext],
        handler: Callable[[ModelRequest[ForceToolContext]], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Makes the turn's first model call after the user's message call the tool the
        run's context names, when the run has a context"""
        context = request.runtime.context
        tool = None if context is None else context.force_tool
        if tool is None:
            return await handler(request)

        typed = next(
            (
                i
                for i in reversed(range(len(request.messages)))
                if isinstance(request.messages[i], HumanMessage)
                and get_notification_metadata(request.messages[i]) is None
            ),
            None,
        )
        if typed is None or any(
            isinstance(message, AIMessage) for message in request.messages[typed:]
        ):
            return await handler(request)

        return await handler(request.override(tool_choice=tool))
