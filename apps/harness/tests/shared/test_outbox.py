import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from uuid import uuid4

import jsonschema
import nats
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import NatsSettings
from src.infrastructure.message_queues import NatsMessageQueue
from src.shared.outbox.constants import QUEUE_SUBJECTS
from src.shared.outbox.enums import Subject
from src.shared.outbox.repository import (
    create_outbox_messages,
    lease_outbox_message,
    update_outbox_message_due,
)
from src.shared.outbox.schemas import (
    CitationRefreshPayload,
    OutboxMessageRead,
    OutboxPayload,
    RunStartedPayload,
    ThreadWakePayload,
)
from src.shared.outbox.worker import OutboxWorker
from tests.conftest import DATABASE_URL, NATS_URL
from tests.features.conftest import _rows

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

LIB = Path(__file__).resolve().parents[4] / "lib" / "nats"
"""The subjects and their messages' JSON Schemas, which every service tests against"""


def _schema(subject: Subject) -> dict[str, object]:
    """The JSON Schema in lib/ of the messages on subject"""
    return json.loads((LIB / f"{subject}.schema.json").read_text())


def _outbox(
    database: Engine,
    payload: OutboxPayload,
    age: str = "0 hours",
) -> None:
    """Adds a message with payload to the outbox, as written age ago"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO outbox (subject, message, created_at)"
                " VALUES (:subject, CAST(:message AS jsonb),"
                " now() - CAST(:age AS interval))"
            ),
            {
                "subject": payload.subject,
                "message": payload.model_dump_json(by_alias=True),
                "age": age,
            },
        )


async def _messages(stream: str) -> list[object]:
    """Every message the stream holds, by sequence"""
    connection = await nats.connect(NATS_URL)
    jetstream = connection.jetstream()
    info = await jetstream.stream_info(stream)
    found = [
        json.loads((await jetstream.get_msg(stream, seq)).data or b"")
        for seq in range(info.state.first_seq, info.state.last_seq + 1)
    ]
    await connection.close()
    return found


@pytest.fixture
async def queue(nats_streams: NatsSettings) -> AsyncIterator[NatsMessageQueue]:
    """The app's message queue, connected"""
    connected = NatsMessageQueue(nats_streams)
    await connected.connect("test")
    yield connected
    await connected.close()


def _due(database: Engine) -> None:
    """Makes every message due now, as the time its process may hold it passing does"""
    with database.begin() as connection:
        connection.execute(text("UPDATE outbox SET next_attempt_at = now()"))


async def _work(
    sessions: async_sessionmaker[AsyncSession],
    handle: Callable[[OutboxMessageRead], Awaitable[bool]],
    until: Callable[[], bool],
    max_attempts: int | None = None,
    slots: asyncio.Semaphore | None = None,
) -> None:
    """Handles the outbox's messages as one process, stopping once until is true"""
    worker = OutboxWorker(
        sessions,
        tuple(Subject),
        handle,
        heartbeat_s=10,
        dead_after_s=30,
        look_s=0.05,
        retry_s=0.05,
        max_attempts=max_attempts,
        slots=slots,
    )
    working = asyncio.create_task(worker.run())
    try:
        async with asyncio.timeout(10):
            while not until():
                await asyncio.sleep(0.02)
    finally:
        working.cancel()
        await asyncio.gather(working, return_exceptions=True)


def _sent(database: Engine) -> Callable[[], bool]:
    """Whether the outbox is empty"""
    return lambda: _rows(database, "SELECT id FROM outbox") == []


def test_each_subject_for_other_services_has_a_json_schema_in_lib():
    assert {path.name for path in LIB.glob("*.schema.json")} == {
        f"{subject}.schema.json" for subject in QUEUE_SUBJECTS
    }
    for subject in QUEUE_SUBJECTS:
        assert _schema(subject)["title"] == subject


def test_the_harness_writes_messages_its_schemas_accept():
    jsonschema.validate(
        RunStartedPayload(run_id="run", user_id=uuid4()).model_dump(
            mode="json", by_alias=True
        ),
        _schema(Subject.runs_started),
    )
    jsonschema.validate(
        CitationRefreshPayload(user_id=uuid4(), source_id=uuid4()).model_dump(
            mode="json", by_alias=True
        ),
        _schema(Subject.citations_refresh),
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"runId": "run"}, _schema(Subject.runs_started))


async def test_each_payload_is_written_on_its_subject(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    user_id, source_id, thread_id = uuid4(), uuid4(), uuid4()

    async with sessions.begin() as session:
        await create_outbox_messages(session, [])
        await create_outbox_messages(
            session,
            [
                RunStartedPayload(run_id="run", user_id=user_id),
                CitationRefreshPayload(user_id=user_id, source_id=source_id),
                ThreadWakePayload(thread_id=thread_id, run_id="run"),
            ],
        )

    assert _rows(database, "SELECT subject, message FROM outbox ORDER BY id") == [
        {
            "subject": "runs.started",
            "message": {"runId": "run", "userId": str(user_id)},
        },
        {
            "subject": "citations.refresh",
            "message": {"userId": str(user_id), "sourceId": str(source_id)},
        },
        {
            "subject": "threads.wake",
            "message": {"threadId": str(thread_id), "runId": "run"},
        },
    ]


async def test_two_processes_take_one_message_once(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    _outbox(database, ThreadWakePayload(thread_id=uuid4(), run_id="run"))

    taken = await asyncio.gather(
        *(lease_outbox_message(sessions, (Subject.threads_wake,), 30) for _ in range(2))
    )

    assert [message.attempts for message in taken if message is not None] == [1]


async def test_a_message_its_process_no_longer_holds_is_taken_again(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    _outbox(database, ThreadWakePayload(thread_id=uuid4(), run_id="run"))
    first = await lease_outbox_message(sessions, (Subject.threads_wake,), 30)
    _due(database)
    second = await lease_outbox_message(sessions, (Subject.threads_wake,), 30)
    assert first is not None and second is not None

    await update_outbox_message_due(sessions, first, 0)
    held = await lease_outbox_message(sessions, (Subject.threads_wake,), 30)
    await update_outbox_message_due(sessions, second, 0)
    third = await lease_outbox_message(sessions, (Subject.threads_wake,), 30)

    assert (first.attempts, second.attempts) == (1, 2)
    assert held is None
    assert third is not None and third.attempts == 3


async def test_a_message_that_fails_holds_up_none_after_it_and_is_tried_again(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    for run in ("first", "second"):
        _outbox(database, RunStartedPayload(run_id=run, user_id=uuid4()))
    tried: list[str] = []

    async def failing_first(message: OutboxMessageRead) -> bool:
        tried.append(json.loads(message.message)["runId"])
        return len(tried) > 1

    await _work(sessions, failing_first, _sent(database))

    assert tried == ["first", "second", "first"]


async def test_a_message_is_dropped_after_its_last_attempt(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    _outbox(database, ThreadWakePayload(thread_id=uuid4(), run_id="run"))
    attempts: list[int] = []

    async def failing(message: OutboxMessageRead) -> bool:
        attempts.append(message.attempts)
        raise RuntimeError

    await _work(sessions, failing, _sent(database), max_attempts=2)

    assert attempts == [1, 2]


async def test_a_slow_message_holds_up_none_while_a_slot_is_free(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    for run in ("slow", "quick"):
        _outbox(database, ThreadWakePayload(thread_id=uuid4(), run_id=run))
    slots = asyncio.Semaphore(2)
    quick_done = asyncio.Event()
    handled: list[str] = []

    async def handle(message: OutboxMessageRead) -> bool:
        run = ThreadWakePayload.model_validate_json(message.message).run_id
        async with slots:
            if run == "slow":
                await quick_done.wait()
            handled.append(run)
            quick_done.set()
        return True

    await _work(sessions, handle, _sent(database), slots=slots)

    assert handled == ["quick", "slow"]


async def test_a_queue_with_no_url_never_connects():
    queue = NatsMessageQueue(NatsSettings())

    await queue.connect("test")

    assert not queue.connected


@pytest.mark.nats
async def test_a_message_left_by_a_crash_before_it_was_sent_is_sent_on_the_next_pass(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    nats_streams: NatsSettings,
    queue: NatsMessageQueue,
):
    refresh = CitationRefreshPayload(user_id=uuid4(), source_id=uuid4())
    _outbox(database, refresh)

    crashed = asyncio.Event()

    async def crash(message: OutboxMessageRead) -> bool:
        crashed.set()
        raise asyncio.CancelledError

    await _work(sessions, crash, crashed.is_set)
    kept = _rows(database, "SELECT subject FROM outbox")
    _due(database)
    await _work(sessions, queue.send, _sent(database))

    assert kept == [{"subject": "citations.refresh"}]
    assert _rows(database, "SELECT id FROM outbox") == []
    assert await _messages(nats_streams.citations_refresh_stream) == [
        refresh.model_dump(mode="json", by_alias=True)
    ]


@pytest.mark.nats
async def test_a_message_sent_before_a_crash_kept_its_row_reaches_others_once(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    nats_streams: NatsSettings,
    queue: NatsMessageQueue,
):
    refresh = CitationRefreshPayload(user_id=uuid4(), source_id=uuid4())
    _outbox(database, refresh)

    crashed = asyncio.Event()

    async def crash_after_sending(message: OutboxMessageRead) -> bool:
        await queue.send(message)
        crashed.set()
        raise asyncio.CancelledError

    await _work(sessions, crash_after_sending, crashed.is_set)
    kept = _rows(database, "SELECT subject FROM outbox")
    _due(database)
    await _work(sessions, queue.send, _sent(database))

    assert kept == [{"subject": "citations.refresh"}]
    assert _rows(database, "SELECT id FROM outbox") == []
    assert await _messages(nats_streams.citations_refresh_stream) == [
        refresh.model_dump(mode="json", by_alias=True)
    ]


@pytest.mark.nats
async def test_a_message_whose_stream_was_deleted_is_kept_until_it_is_set_up_again(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    nats_streams: NatsSettings,
    queue: NatsMessageQueue,
):
    started = RunStartedPayload(run_id="run", user_id=uuid4())
    _outbox(database, started)
    connection = await nats.connect(NATS_URL)
    await connection.jetstream().delete_stream(nats_streams.runs_started_stream)
    await connection.close()

    sent: list[bool] = []

    async def send(message: OutboxMessageRead) -> bool:
        sent.append(await queue.send(message))
        return sent[-1]

    await _work(sessions, send, _sent(database))

    assert sent == [False, True]
    assert _rows(database, "SELECT id FROM outbox") == []
    assert await _messages(nats_streams.runs_started_stream) == [
        started.model_dump(mode="json", by_alias=True)
    ]


@pytest.mark.nats
async def test_only_an_old_started_run_is_dropped_unsent(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    nats_streams: NatsSettings,
    queue: NatsMessageQueue,
):
    refresh = CitationRefreshPayload(user_id=uuid4(), source_id=uuid4())
    started = RunStartedPayload(run_id="new", user_id=uuid4())
    _outbox(database, refresh, "25 hours")
    _outbox(
        database,
        RunStartedPayload(run_id="old", user_id=uuid4()),
        "25 hours",
    )
    _outbox(database, started)

    await _work(sessions, queue.send, _sent(database))

    assert await _messages(nats_streams.runs_started_stream) == [
        started.model_dump(mode="json", by_alias=True)
    ]
    assert await _messages(nats_streams.citations_refresh_stream) == [
        refresh.model_dump(mode="json", by_alias=True)
    ]
    assert _rows(database, "SELECT id FROM outbox") == []
