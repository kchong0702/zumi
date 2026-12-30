from typing import Any, override
from uuid import UUID, uuid4

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.middlewares.spend_limit_middleware import daily_limit_answer
from src.agents.zumi.middlewares.research_mode_middleware import ModeState
from src.core.config import SpendSettings


class DailyLimitMiddleware(AgentMiddleware[ModeState]):
    state_schema = ModeState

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
        self, state: ModeState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends the turn at the limit, with no answer when it adds no message, such as a
        wake, whose news the next turn under the limit tells"""
        text = await daily_limit_answer(self._sessions, self._user_id, self._spend)
        if text is None:
            return None
        ended = {"over_daily_limit": True, "jump_to": "end"}
        if not isinstance(state["messages"][-1], HumanMessage):
            return ended
        answer = AIMessage(text, id=str(uuid4()))
        await adispatch_custom_event(
            CustomEventNames.ManuallyEmitMessage,
            {"message_id": answer.id, "message": answer.text},
        )
        return {**ended, "messages": [answer]}
