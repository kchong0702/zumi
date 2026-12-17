from datetime import UTC, datetime, time
from typing import Any, NotRequired, override
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncEngine

from src.core.config import SpendSettings
from src.infrastructure.persistence import list_model_tokens

SPEND_REACHED = "You reached today's research spend limit"
"""What starts the research agent's answer when the user's spend today reached the
limit"""


class SpendLimitState(AgentState):
    refresh: NotRequired[str | None]
    """The snapshot a refresh run refreshes, none in a research call"""

    answered_in_code: NotRequired[bool]
    """Whether code wrote the research call's answer, which the completion gate then
    leaves as it is"""


class SpendLimitMiddleware(AgentMiddleware[SpendLimitState]):
    state_schema = SpendLimitState

    def __init__(
        self, engine: AsyncEngine, user_id: UUID, settings: SpendSettings
    ) -> None:
        """Refuses to start research for user_id once their runs spent [spend]
        daily_usd since midnight UTC"""
        super().__init__()
        self._engine = engine
        """The engine on the harness's tables, which hold each run's tokens"""

        self._user_id = user_id
        """The user the research is for"""

        self._settings = settings
        """The day's limit and each model's price"""

    async def _spent_today(self) -> float:
        """The US dollars the user's runs created since midnight UTC spent on the
        models [spend.prices] prices"""
        return sum(
            (
                tokens.input_tokens * price.input_usd_per_mtok
                + tokens.output_tokens * price.output_usd_per_mtok
            )
            / 1_000_000
            for tokens in await list_model_tokens(
                self._engine,
                self._user_id,
                datetime.combine(datetime.now(UTC).date(), time(), UTC),
            )
            if (price := self._settings.prices.get(tokens.model or "")) is not None
        )

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: SpendLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends a research call, but not a refresh run, before any model call with an
        answer code wrote once the user's spend today reached the limit"""
        if state.get("refresh") is not None:
            return None
        if await self._spent_today() < self._settings.daily_usd:
            return None
        return {
            "messages": [
                AIMessage(
                    f"{SPEND_REACHED} of ${self._settings.daily_usd:.2f}, so I can't "
                    "start this research. The limit resets at midnight UTC."
                )
            ],
            "answered_in_code": True,
            "jump_to": "end",
        }
