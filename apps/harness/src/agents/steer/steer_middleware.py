from typing import Any, override
from uuid import UUID

from ag_ui_langgraph.utils import agui_messages_to_langchain
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.callbacks import adispatch_custom_event
from langgraph.config import get_config
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.repository import update_steered_runs
from src.infrastructure.event_streams.run_event_stream import RunEventStream

MESSAGES_STEERED = "messages_steered"
"""The name of the custom event that lists the queued runs whose messages joined the
run"""


class SteerMiddleware(AgentMiddleware):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        event_stream: RunEventStream,
        agent: str,
    ) -> None:
        """Adds the messages the user sent to steer the thread's running run of agent
        to its conversation before each model call"""
        super().__init__()
        self._sessions = sessions
        self._event_stream = event_stream
        self._agent = agent

    @override
    async def abefore_model(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Adds the messages queued to steer the run's thread to its conversation,
        oldest first, and tells the client which runs they were"""
        run_id = get_config()["metadata"].get("run_id")
        if run_id is None:
            return None
        turns = await update_steered_runs(
            self._sessions, self._event_stream, UUID(run_id), self._agent
        )
        if not turns:
            return None
        await adispatch_custom_event(
            MESSAGES_STEERED, {"runIds": [turn.run_id for turn in turns]}
        )
        return {
            "messages": agui_messages_to_langchain(
                [message for turn in turns for message in turn.messages]
            )
        }
