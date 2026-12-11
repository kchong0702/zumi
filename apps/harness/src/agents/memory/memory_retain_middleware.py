from typing import override
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime

from src.agents.memory.memory_store import MemoryStore


class MemoryRetainMiddleware(AgentMiddleware):
    def __init__(self, store: MemoryStore, user_id: UUID) -> None:
        """Hands the memory store what the user said in each finished turn"""
        super().__init__()
        self._store = store
        self._user_id = user_id

    @override
    async def aafter_agent(self, state: AgentState, runtime: Runtime) -> None:
        """Retains the turn's user message under its id, and nothing the agent or a tool
        wrote"""
        message = next(
            message
            for message in reversed(state["messages"])
            if isinstance(message, HumanMessage)
        )
        await self._store.retain(self._user_id, message.id, message.text)
