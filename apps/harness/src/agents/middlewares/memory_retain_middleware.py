from typing import Annotated, Any, NotRequired, override
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import PrivateStateAttr
from langchain_core.messages import HumanMessage, get_notification_metadata
from langgraph.runtime import Runtime

from src.agents.middlewares.memory_store import MemoryStore


class MemoryRetainState(AgentState):
    turn_message: NotRequired[Annotated[HumanMessage | None, PrivateStateAttr]]
    """The user's message the turn started with, until the turn retains it"""


class MemoryRetainMiddleware(AgentMiddleware[MemoryRetainState]):
    state_schema = MemoryRetainState

    def __init__(self, store: MemoryStore, user_id: UUID) -> None:
        """Hands the memory store what the user said in each finished turn"""
        super().__init__()
        self._store = store
        self._user_id = user_id

    @override
    async def abefore_agent(
        self, state: MemoryRetainState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Keeps the turn's input, the last message when the turn starts, when the user
        sent it; a turn that starts with any other message keeps what a run that did
        not finish saved"""
        message = state["messages"][-1]
        if (
            not isinstance(message, HumanMessage)
            or get_notification_metadata(message) is not None
        ):
            return None
        return {"turn_message": message}

    @override
    async def aafter_agent(
        self, state: MemoryRetainState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Retains the user's message the turn started with under its id, and nothing
        the agent, a tool or a summary wrote"""
        message = state.get("turn_message")
        if message is None:
            return None
        await self._store.retain(self._user_id, message.id, message.text)
        return {"turn_message": None}
