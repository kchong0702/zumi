from collections.abc import AsyncGenerator
from typing import Protocol
from uuid import UUID

from ag_ui.core import BaseEvent
from sqlalchemy.ext.asyncio import AsyncSession

from src.features.runs.enums import RunSignal
from src.features.runs.schemas import RunEventRead


class RunEventStream(Protocol):
    async def append(
        self, session: AsyncSession, run_id: UUID, agent: str, event: BaseEvent
    ) -> int:
        """Adds agent's event to the run's events in session's transaction and returns
        its id; once it commits, the run's readers in every process get it"""

    def read(self, run_id: UUID, after: int) -> AsyncGenerator[RunEventRead]:
        """The run's events recorded after the event id after, then each new one until
        the run ends"""

    async def signal(
        self, session: AsyncSession, signal: RunSignal, run_id: UUID
    ) -> None:
        """Sends the signal about the run to every process once session's transaction
        commits"""

    def listen(self) -> AsyncGenerator[tuple[RunSignal, UUID]]:
        """Wakes this process's readers when any process appends, and gives each signal
        with its run's id, until closed"""
