from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.agui.served_agent import ServedAgent
from src.core.exceptions import InvalidInput, NotFound
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import (
    get_or_create_thread,
    get_thread,
    list_deep_research_progress,
    list_thread_messages,
    list_threads,
)
from src.features.threads.schemas import DeepResearchProgress, MessageRead, ThreadRead


class ThreadService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        agents: dict[ThreadKind, ServedAgent],
    ) -> None:
        """Holds the sessions on the harness's tables and the agent serving each thread
        kind"""
        self._sessions = sessions
        self._agents = agents

    async def get(self, user_id: UUID, thread_id: str) -> ThreadRead:
        """One of the user's threads; 404 when they have none by that id"""
        try:
            parsed_id = UUID(thread_id)
        except ValueError as error:
            raise NotFound(f"No thread {thread_id}") from error
        found = await get_thread(self._sessions, user_id, parsed_id)
        if found is None:
            raise NotFound(f"No thread {thread_id}")
        return found

    async def open(
        self, user_id: UUID, kind: ThreadKind, subject: str | None
    ) -> ThreadRead:
        """The user's thread of the kind, on the subject, made on first use; a new one
        every time for research; 422 for a kind no agent runs on"""
        if kind not in self._agents:
            raise InvalidInput(f"No agent runs on a {kind} thread")
        return await get_or_create_thread(self._sessions, user_id, kind, subject)

    async def messages(
        self, thread_id: UUID, before: datetime | None, limit: int
    ) -> list[MessageRead]:
        """The thread's latest messages, oldest first, written before before when given"""
        return await list_thread_messages(self._sessions, thread_id, before, limit)

    async def deep_research(self, user_id: UUID) -> list[DeepResearchProgress]:
        """The user's deep research that waits for them or is running, newest first"""
        return await list_deep_research_progress(self._sessions, user_id)

    async def list(
        self,
        user_id: UUID,
        kind: ThreadKind | None,
        subject: str | None,
        limit: int,
        offset: int,
    ) -> list[ThreadRead]:
        """A page of the user's threads, newest first, only of kind and on subject when
        given"""
        return await list_threads(self._sessions, user_id, kind, subject, limit, offset)
