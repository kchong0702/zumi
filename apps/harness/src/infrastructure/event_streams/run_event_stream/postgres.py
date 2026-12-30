import asyncio
import math
from collections.abc import AsyncGenerator
from contextlib import suppress
from uuid import UUID

import structlog
from ag_ui.core import BaseEvent, EventType
from psycopg import AsyncConnection, sql
from sqlalchemy import Text, and_, cast, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import DatabaseSettings, RunSettings
from src.db.engine import psycopg_url
from src.features.approvals.constants import ACTION_RAN
from src.features.runs.constants import OPEN_STATUSES
from src.features.runs.enums import RunSignal
from src.features.runs.models import Run, RunEvent
from src.features.runs.schemas import RunEventRead
from src.features.sources.constants import SOURCES_CITED

_CHANNEL = "run_events"
"""Notified with a run's id when the run records an event"""


class PostgresRunEventStream:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        database: DatabaseSettings,
        settings: RunSettings,
    ) -> None:
        """Keeps run events in run_events, and reaches other processes with NOTIFY"""
        self._sessions = sessions
        """Sessions for reading events"""

        self._database = database
        """Where to listen for new events and signals"""

        self._settings = settings
        """How often to probe the listening connection, and how long a reader waits
        before it looks again"""

        self._readers: dict[UUID, set[asyncio.Event]] = {}
        """What wakes each of this process's readers, by run id"""

    async def _notify(self, session: AsyncSession, channel: str, run_id: UUID) -> None:
        """Sends run_id to every process listening on the harness schema's channel,
        once session's transaction commits"""
        await session.execute(
            select(
                func.pg_notify(
                    func.concat(func.current_schema(), f".{channel}"), str(run_id)
                )
            )
        )

    async def append(
        self, session: AsyncSession, run_id: UUID, agent: str, event: BaseEvent
    ) -> int:
        """Inserts agent's event in session's transaction, which wakes every process
        reading the run once it commits, and returns the event's id"""
        recorded = await session.execute(
            insert(RunEvent)
            .values(
                run_id=run_id,
                agent=agent,
                event=event.model_dump(mode="json", by_alias=True),
            )
            .returning(RunEvent.id)
        )
        await self._notify(session, _CHANNEL, run_id)
        return recorded.scalar_one()

    async def signal(
        self, session: AsyncSession, signal: RunSignal, run_id: UUID
    ) -> None:
        """Sends the signal about the run to every process once session's transaction
        commits"""
        await self._notify(session, signal, run_id)

    async def _events(
        self, run_id: UUID, after: int
    ) -> tuple[bool, list[RunEventRead]]:
        """Whether the run hasn't ended, and its events after the event id after but
        sources_cited and action_ran ones, in order"""
        async with self._sessions() as session:
            running = (
                await session.scalar(select(Run.status).where(Run.id == run_id))
                in OPEN_STATUSES
            )
            rows = (
                await session.execute(
                    select(RunEvent.id, cast(RunEvent.event, Text).label("data"))
                    .where(
                        RunEvent.run_id == run_id,
                        RunEvent.id > after,
                        ~and_(
                            RunEvent.type == EventType.CUSTOM,
                            RunEvent.event["name"].astext.in_(
                                (SOURCES_CITED, ACTION_RAN)
                            ),
                        ),
                    )
                    .order_by(RunEvent.id)
                )
            ).all()
        return running, [RunEventRead.model_validate(row._asdict()) for row in rows]

    async def read(self, run_id: UUID, after: int) -> AsyncGenerator[RunEventRead]:
        """The run's events after the event id after, then each new one until the run
        ends, looking again when a NOTIFY wakes it or after poll_s"""
        woken = asyncio.Event()
        self._readers.setdefault(run_id, set()).add(woken)
        try:
            while True:
                woken.clear()
                running, events = await self._events(run_id, after)
                for event in events:
                    yield event
                    after = event.id
                if not running:
                    return
                with suppress(TimeoutError):
                    async with asyncio.timeout(self._settings.poll_s):
                        await woken.wait()
        finally:
            self._readers[run_id].discard(woken)
            if not self._readers[run_id]:
                del self._readers[run_id]

    async def _notified(self) -> AsyncGenerator[tuple[str, UUID]]:
        """Each notification's channel and run id, on a connection of its own probed
        every heartbeat_s; raises when it fails"""
        probe_s = math.ceil(self._settings.heartbeat_s)
        async with await AsyncConnection.connect(
            psycopg_url(self._database),
            autocommit=True,
            options=f"-c search_path={self._database.schema_name}",
            keepalives=1,
            keepalives_idle=probe_s,
            keepalives_interval=probe_s,
            keepalives_count=3,
        ) as connection:
            schema = await (
                await connection.execute("SELECT current_schema()")
            ).fetchone()
            channels = {f"{schema[0]}.{name}": name for name in (*RunSignal, _CHANNEL)}
            for channel in channels:
                await connection.execute(
                    sql.SQL("LISTEN {}").format(sql.Identifier(channel))
                )
            async for notification in connection.notifies():
                yield channels[notification.channel], UUID(notification.payload)

    async def listen(self) -> AsyncGenerator[tuple[RunSignal, UUID]]:
        """Wakes this process's readers of each run with a new event, and gives each
        signal with its run's id, listening again with backoff up to poll_s after the
        connection fails"""
        backoff_s = 1.0
        while True:
            try:
                async for channel, run_id in self._notified():
                    backoff_s = 1.0
                    if channel != _CHANNEL:
                        yield RunSignal(channel), run_id
                        continue
                    for woken in self._readers.get(run_id, ()):
                        woken.set()
            except Exception:
                structlog.stdlib.get_logger().exception(
                    "listening for notifications failed"
                )
            await asyncio.sleep(backoff_s)
            backoff_s = min(backoff_s * 2, self._settings.poll_s)
