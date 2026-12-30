from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Annotated, Any, NotRequired, override
from uuid import UUID

from babel.numbers import format_currency
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import SpendSettings
from src.features.runs.repository import get_run_spend, get_spend
from src.features.sources.repository import create_refresh_tomorrow

SPEND_REACHED = "You've reached your daily limit"
"""What starts the answer to a turn once the user's spend today reached the limit"""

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


async def daily_limit_answer(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, settings: SpendSettings
) -> str | None:
    """The answer to a turn once user_id's runs spent daily_limit since midnight UTC,
    none before"""
    if await spent_today(sessions, user_id, settings.currency) < settings.daily_limit:
        return None

    limit = format_currency(settings.daily_limit, settings.currency, locale="en_US")
    return (
        f"{SPEND_REACHED} of {limit}. You can raise it in Usage, or carry on after it "
        "resets."
    )


class SpendLimitState(AgentState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""

    answered_in_code: NotRequired[bool]
    """Whether code wrote the research call's answer, which the completion gate then
    leaves as it is"""

    over_daily_limit: NotRequired[Annotated[bool, UntrackedValue, PrivateStateAttr]]
    """Whether the daily limit ended this run, never checkpointed"""


class SpendLimitMiddleware(AgentMiddleware[SpendLimitState]):
    state_schema = SpendLimitState

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        run_id: UUID,
        settings: SpendSettings,
    ) -> None:
        """Refuses to start research once run_id cost run_limit, and research or a
        refresh once user_id's runs spent daily_limit since midnight UTC"""
        super().__init__()
        self._sessions = sessions
        """Sessions on the harness's tables, which hold what each call cost"""

        self._user_id = user_id
        """The user the research is for"""

        self._settings = settings
        """The user's limits"""

        self._run_id = run_id
        """The run that asks for the research"""

    async def _ended(self) -> dict[str, Any] | None:
        """The update that ends the turn at the daily limit, none under it"""
        answer = await daily_limit_answer(self._sessions, self._user_id, self._settings)
        if answer is None:
            return None
        return {
            "messages": [AIMessage(answer)],
            "answered_in_code": True,
            "over_daily_limit": True,
            "jump_to": "end",
        }

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: SpendLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a research call at the run's or the daily limit before any model call,
        and a refresh run at the daily limit, sending it again the next day"""
        refresh = state.get("refresh")
        if (
            refresh is None
            and await get_run_spend(
                self._sessions, self._run_id, self._settings.currency
            )
            >= self._settings.run_limit
        ):
            limit = format_currency(
                self._settings.run_limit, self._settings.currency, locale="en_US"
            )
            return {
                "messages": [
                    AIMessage(
                        f"{RUN_SPEND_REACHED}, {limit}, so I can't start this research."
                    )
                ],
                "answered_in_code": True,
                "jump_to": "end",
            }
        ended = await self._ended()
        if ended is not None and refresh is not None:
            await create_refresh_tomorrow(self._sessions, self._user_id, UUID(refresh))
        return ended

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: SpendLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a turn in which the user just started or changed a deep research plan
        once their spend today reached its limit"""
        last = state["messages"][-1]
        if (
            not isinstance(last, ToolMessage)
            or last.name != "write_research_plan"
            or last.status == "error"
        ):
            return None
        ended = await self._ended()
        return None if ended is None else {**ended, "research_plan": None}
