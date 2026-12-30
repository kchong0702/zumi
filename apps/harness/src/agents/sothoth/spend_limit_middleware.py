from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any, NotRequired, override
from uuid import UUID

from babel.numbers import format_currency
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SpendSettings
from src.features.runs.repository import get_run_spend, get_spend

SPEND_REACHED = "You reached today's research spend limit"
"""What starts the research agent's answer when the user's spend today reached the
limit"""

RUN_SPEND_REACHED = "You reached your cost limit for one run"
"""What starts the research agent's answer when the run that asks it reached the limit
before research started"""


async def spent_today(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, currency: str
) -> Decimal:
    """What user_id's runs cost in currency since midnight UTC, those still going
    included"""
    return await get_spend(
        sessions,
        user_id,
        datetime.combine(datetime.now(UTC).date(), time(), UTC),
        currency,
    )


class SpendLimitState(AgentState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""

    answered_in_code: NotRequired[bool]
    """Whether code wrote the research call's answer, which the completion gate then
    leaves as it is"""


class SpendLimitMiddleware(AgentMiddleware[SpendLimitState]):
    state_schema = SpendLimitState

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        run_id: UUID,
        settings: SpendSettings,
    ) -> None:
        """Refuses to start research for user_id once run_id cost run_limit or their
        runs spent daily_limit since midnight UTC"""
        super().__init__()
        self._sessions = sessions
        """Sessions on the harness's tables, which hold what each call cost"""

        self._user_id = user_id
        """The user the research is for"""

        self._settings = settings
        """The user's limits"""

        self._run_id = run_id
        """The run that asks for the research"""

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: SpendLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a research call, but not a refresh run, before any model call with an
        answer code wrote once the run's cost or the user's spend today reached its
        limit"""
        if state.get("refresh") is not None:
            return None
        if (
            await get_run_spend(self._sessions, self._run_id, self._settings.currency)
            >= self._settings.run_limit
        ):
            limit = format_currency(
                self._settings.run_limit, self._settings.currency, locale="en_US"
            )
            answer = f"{RUN_SPEND_REACHED}, {limit}, so I can't start this research."
        elif (
            await spent_today(self._sessions, self._user_id, self._settings.currency)
            >= self._settings.daily_limit
        ):
            limit = format_currency(
                self._settings.daily_limit, self._settings.currency, locale="en_US"
            )
            answer = (
                f"{SPEND_REACHED} of {limit}, so I can't start this research. "
                "The limit resets at midnight UTC."
            )
        else:
            return None
        return {
            "messages": [AIMessage(answer)],
            "answered_in_code": True,
            "jump_to": "end",
        }
