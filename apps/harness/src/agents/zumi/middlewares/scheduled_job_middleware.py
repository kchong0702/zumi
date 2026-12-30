from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, NotRequired, override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import (
    AnyMessage,
    HumanMessage,
    add_notification_metadata,
    get_notification_metadata,
)
from langgraph.runtime import Runtime

from src.agents.prompt import read_prompt

SCHEDULE = "schedule"
"""The source of a run the Zumi API starts for a due job, and of its message"""


class ScheduledJobState(AgentState):
    source: NotRequired[str]
    """What started the turn: the user, an eval command or a due job"""


@cache
def _job_prompt() -> Template:
    """What the model is told about a due job"""
    return Template(read_prompt(Path(__file__).parents[1] / "prompts/scheduled_job.md"))


def _told(message: AnyMessage) -> AnyMessage:
    """The message as the model reads it: a due job's inside what it is told about it"""
    metadata = get_notification_metadata(message)
    if metadata is None or metadata["source"] != SCHEDULE:
        return message
    return message.model_copy(
        update={"content": _job_prompt().substitute(task=message.text)}
    )


class ScheduledJobMiddleware(AgentMiddleware[ScheduledJobState]):
    state_schema = ScheduledJobState

    @override
    async def abefore_agent(
        self, state: ScheduledJobState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Marks the message of a turn a due job started as not typed by the user"""
        message = state["messages"][-1]
        if (
            state.get("source") != SCHEDULE
            or not isinstance(message, HumanMessage)
            or get_notification_metadata(message) is not None
        ):
            return None
        return {"messages": [add_notification_metadata(message, source=SCHEDULE)]}

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Tells the model which messages are due jobs and what to do with them"""
        return await handler(
            request.override(messages=[_told(message) for message in request.messages])
        )
