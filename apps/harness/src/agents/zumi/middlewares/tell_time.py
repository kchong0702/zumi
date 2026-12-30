from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from string import Template
from typing import NotRequired
from zoneinfo import ZoneInfo

from langchain.agents.middleware import (
    AgentState,
    ModelRequest,
    ModelResponse,
    wrap_model_call,
)
from langchain_core.messages import SystemMessage

from src.agents.prompt import read_prompt


class TimeState(AgentState):
    timezone: NotRequired[str]
    """The IANA name of the timezone the user last wrote from"""


@cache
def _prompt(name: str) -> Template:
    """The prompt of that file name beside this module"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/middlewares" / name)
    )


def user_time(timezone: str | None) -> tuple[str, bool]:
    """The day and time in timezone, or in UTC when it isn't known, and whether it is"""
    try:
        zone = None if timezone is None else ZoneInfo(timezone)
    except (OSError, ValueError, KeyError):
        zone = None
    return f"{datetime.now(zone or UTC):%A %d %B %Y, %H:%M}", zone is not None


@wrap_model_call(state_schema=TimeState)
async def tell_time(
    request: ModelRequest,
    handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
) -> ModelResponse:
    """Tells the model the time where the user is, in UTC without a known timezone"""
    timezone = request.state.get("timezone")
    now, known = user_time(timezone)
    told = (
        _prompt("tell_time.md").substitute(now=now, timezone=timezone)
        if known
        else _prompt("tell_time_unknown.md").substitute(now=now)
    )
    return await handler(
        request.override(
            system_message=SystemMessage(
                content_blocks=[
                    *request.system_message.content_blocks,
                    {
                        "type": "text",
                        "text": f"\n\n{told}",
                    },
                ]
            )
        )
    )
