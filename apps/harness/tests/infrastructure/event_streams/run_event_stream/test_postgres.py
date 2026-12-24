import asyncio
import json
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from ag_ui.core import CustomEvent
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.enums import RunSignal
from src.features.runs.schemas import RunEventRead
from src.infrastructure.event_streams.run_event_stream import PostgresRunEventStream
from tests.conftest import DATABASE_URL, event_stream_on

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

WAKE_S = 10
"""Longest a woken reader takes, well under the 30 s after which it looks again"""


async def _listeners(database: Engine, count: int) -> list[int]:
    """The backends listening for the test schema's run events, once there are count"""
    async with asyncio.timeout(WAKE_S):
        while True:
            with database.connect() as connection:
                found = connection.execute(
                    text(
                        "SELECT pid FROM pg_stat_activity WHERE query ="
                        " format('LISTEN %I', current_schema() || '.run_events')"
                    )
                ).scalars()
                pids = list(found)
            if len(pids) == count:
                return pids
            await asyncio.sleep(0.05)


@pytest.fixture
def signals() -> asyncio.Queue[tuple[RunSignal, str]]:
    """The signals the process of reading got"""
    return asyncio.Queue()


@pytest.fixture
async def reading(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    signals: asyncio.Queue[tuple[RunSignal, str]],
) -> AsyncIterator[PostgresRunEventStream]:
    """The run event stream of another process, which listens"""
    stream = event_stream_on(sessions)

    async def listen() -> None:
        """Keeps each signal in signals"""
        async for signal in stream.listen():
            signals.put_nowait(signal)

    listening = asyncio.create_task(listen())
    await _listeners(database, 1)
    yield stream
    listening.cancel()
    await asyncio.gather(listening, return_exceptions=True)


async def _append(
    sessions: async_sessionmaker[AsyncSession], run_id: str, name: str
) -> int:
    """Appends a custom event called name as a process of its own"""
    async with sessions.begin() as session:
        return await event_stream_on(sessions).append(
            session, run_id, "zumi", CustomEvent(name=name, value=None)
        )


def _name(event: RunEventRead) -> str:
    """The name of the recorded custom event"""
    return json.loads(event.data)["name"]


async def test_a_reader_gets_another_processs_event_once_it_commits(
    sessions: async_sessionmaker[AsyncSession],
    reading: PostgresRunEventStream,
    run_id: str,
):
    events = reading.read(run_id, 0)
    following = asyncio.create_task(anext(events))
    async with sessions.begin() as session:
        recorded = await event_stream_on(sessions).append(
            session, run_id, "zumi", CustomEvent(name="first", value=None)
        )
        await asyncio.sleep(0.3)
        assert not following.done()

    async with asyncio.timeout(WAKE_S):
        event = await following
    await events.aclose()

    assert (event.id, _name(event)) == (recorded, "first")


async def test_an_event_whose_transaction_rolls_back_is_never_read(
    sessions: async_sessionmaker[AsyncSession],
    reading: PostgresRunEventStream,
    run_id: str,
):
    async with sessions() as session:
        await event_stream_on(sessions).append(
            session, run_id, "zumi", CustomEvent(name="undone", value=None)
        )
        await session.rollback()
    await _append(sessions, run_id, "kept")

    events = reading.read(run_id, 0)
    async with asyncio.timeout(WAKE_S):
        assert _name(await anext(events)) == "kept"
    await events.aclose()


async def test_reading_an_ended_run_gives_its_later_events_and_stops(
    sessions: async_sessionmaker[AsyncSession], database: Engine, run_id: str
):
    first = await _append(sessions, run_id, "first")
    await _append(sessions, run_id, "second")
    await _append(sessions, run_id, "sources_cited")
    await _append(sessions, run_id, "action_ran")
    with database.begin() as connection:
        connection.execute(text("UPDATE runs SET status = 'finished'"))

    async with asyncio.timeout(WAKE_S):
        read = [
            _name(event)
            async for event in event_stream_on(sessions).read(run_id, first)
        ]
        unknown = [
            event async for event in event_stream_on(sessions).read(str(uuid4()), 0)
        ]

    assert read == ["second"]
    assert unknown == []


@pytest.mark.parametrize("signal", RunSignal)
async def test_a_signal_reaches_another_process_once_it_commits(
    sessions: async_sessionmaker[AsyncSession],
    reading: PostgresRunEventStream,
    signals: asyncio.Queue[tuple[RunSignal, str]],
    run_id: str,
    signal: RunSignal,
):
    async with sessions.begin() as session:
        await event_stream_on(sessions).signal(session, signal, run_id)
        await asyncio.sleep(0.2)
        assert signals.empty()

    async with asyncio.timeout(WAKE_S):
        assert await signals.get() == (signal, run_id)


async def test_readers_and_signals_reach_again_after_the_listening_connection_drops(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    reading: PostgresRunEventStream,
    signals: asyncio.Queue[tuple[RunSignal, str]],
    run_id: str,
):
    events = reading.read(run_id, 0)
    following = asyncio.create_task(anext(events))
    [dropped] = await _listeners(database, 1)
    with database.begin() as connection:
        connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": dropped})
    await _listeners(database, 0)
    await _listeners(database, 1)

    await _append(sessions, run_id, "after the drop")
    async with sessions.begin() as session:
        await event_stream_on(sessions).signal(session, RunSignal.cancel, run_id)

    async with asyncio.timeout(WAKE_S):
        assert _name(await following) == "after the drop"
        assert await signals.get() == (RunSignal.cancel, run_id)
    await events.aclose()
