from typing import Annotated, Any, NotRequired, override
from uuid import UUID, uuid4

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentMiddleware, AgentState, hook_config
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage
from langgraph.channels.untracked_value import UntrackedValue
from langgraph.config import get_config
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.middlewares.spend_limit_middleware import daily_limit_answer
from src.core.config import SpendSettings
from src.features.runs.repository import create_wake_tomorrow


class DailyLimitState(AgentState):
    over_daily_limit: NotRequired[Annotated[bool, UntrackedValue, PrivateStateAttr]]
    """Whether the daily limit ended this run, never checkpointed"""


class DailyLimitMiddleware(AgentMiddleware[DailyLimitState]):
    state_schema = DailyLimitState

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        user_id: UUID,
        spend: SpendSettings,
    ) -> None:
        """Answers a new turn of user_id's in code once their runs spent daily_limit
        since midnight UTC"""
        super().__init__()
        self._sessions = sessions
        self._user_id = user_id
        self._spend = spend

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_agent(
        self, state: DailyLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends the turn at the limit; one that adds no message, a wake, with no answer,
        waking the thread again the next day"""
        text = await daily_limit_answer(self._sessions, self._user_id, self._spend)
        if text is None:
            return None
        ended = {"over_daily_limit": True, "jump_to": "end"}
        config = get_config()
        run_id = config["metadata"]["run_id"]
        if state["messages"][-1].id != run_id:
            await create_wake_tomorrow(
                self._sessions,
                UUID(config["configurable"]["thread_id"]),
                UUID(run_id),
            )
            return ended
        answer = AIMessage(text, id=str(uuid4()))
        await adispatch_custom_event(
            CustomEventNames.ManuallyEmitMessage,
            {"message_id": answer.id, "message": answer.text},
        )
        return {**ended, "messages": [answer]}
