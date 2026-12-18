import json
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4

import jsonschema
import nats
import pytest
from ag_ui.core import RunErrorEvent, RunFinishedEvent
from nats.aio.client import Client
from nats.js import JetStreamContext
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.clients.jetstream import publish, put_streams
from src.core.config import NatsSettings
from src.infrastructure.persistence import (
    OutboxMessage,
    Refresh,
    RunEnd,
    RunErrorCode,
    RunStarted,
    RunStatus,
    Subject,
    Wake,
    relay_outbox,
    update_run_end,
)
from src.infrastructure.sources import pinned
from tests.app.agui.test_router import _rows
from tests.conftest import DATABASE_URL, NATS_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

LIB = Path(__file__).resolve().parents[5] / "lib" / "nats"
"""The subjects and their messages' JSON Schemas, which every service tests against"""


class Crash(Exception):
    pass


def _schema(subject: Subject) -> dict[str, object]:
    """The JSON Schema in lib/ of the messages on subject"""
    return json.loads((LIB / f"{subject}.schema.json").read_text())


def _task_run(database: Engine, parent: bool = True) -> tuple[UUID | None, str]:
    """A pending run of a research thread of a new user's, which the user's general
    thread started when parent is set, with that thread's id"""
    user = uuid4()
    with database.begin() as connection:
        zumi = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) VALUES (:user, 'general') RETURNING id"
            ),
            {"user": user},
        ).scalar_one()
        task = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind, parent_thread_id)"
                " VALUES (:user, 'research', :parent) RETURNING id"
            ),
            {"user": user, "parent": zumi if parent else None},
        ).scalar_one()
        run = str(uuid4())
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id, status, input)"
                " VALUES (:run, :thread, 'harness', 'pending', '{}')"
            ),
            {"run": run, "thread": task},
        )
    return (zumi if parent else None), run


async def _end(
    engine: AsyncEngine, run_id: str, error_code: RunErrorCode | None = None
) -> None:
    """Ends the pending run, as an error with error_code when given"""
    event = (
        RunFinishedEvent(thread_id="t", run_id=run_id)
        if error_code is None
        else RunErrorEvent(message="failed", code=error_code)
    )
    async with engine.connect() as connection:
        await update_run_end(
            connection,
            run_id,
            None,
            "sothoth",
            RunEnd(
                status=RunStatus.finished if error_code is None else RunStatus.error,
                error_code=error_code,
                error=None,
                event=event,
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
                model_usage=[],
                tool_usage=[],
            ),
            timedelta(days=7),
            pinned,
        )


async def _jetstream(settings: NatsSettings) -> tuple[Client, JetStreamContext]:
    """A connection to the test's NATS with the harness's streams set up"""
    connection = await nats.connect(NATS_URL)
    jetstream = connection.jetstream()
    await put_streams(jetstream, settings, 3, 30)
    return connection, jetstream


async def _published(jetstream: JetStreamContext, message: OutboxMessage) -> bool:
    """Publishes the message as the runner does when JetStream has it"""
    await publish(jetstream, message)
    return True


async def _wakes(jetstream: JetStreamContext, settings: NatsSettings) -> list[object]:
    """Every message the wakes stream holds, by sequence"""
    info = await jetstream.stream_info(settings.wakes_stream)
    return [
        json.loads((await jetstream.get_msg(settings.wakes_stream, seq)).data or b"")
        for seq in range(info.state.first_seq, info.state.last_seq + 1)
    ]


def test_each_subject_has_a_json_schema_in_lib():
    assert {path.name for path in LIB.glob("*.schema.json")} == {
        f"{subject}.schema.json" for subject in Subject
    }
    for subject in Subject:
        assert _schema(subject)["title"] == subject


def test_the_harness_writes_messages_its_schemas_accept():
    jsonschema.validate(
        Wake(thread_id=uuid4(), run_id="run").model_dump(mode="json", by_alias=True),
        _schema(Subject.wakes),
    )
    jsonschema.validate(
        RunStarted(run_id="run", user_id=uuid4(), agent="zumi").model_dump(
            mode="json", by_alias=True
        ),
        _schema(Subject.runs_started),
    )
    jsonschema.validate(
        Refresh(user_id=uuid4(), source_id=uuid4()).model_dump(
            mode="json", by_alias=True
        ),
        _schema(Subject.refreshes),
    )
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"threadId": str(uuid4())}, _schema(Subject.wakes))


async def test_only_a_task_run_whose_resume_wasnt_refused_writes_a_wake(
    database: Engine, engine: AsyncEngine
):
    zumi, woken = _task_run(database)
    _, refused = _task_run(database)
    _, alone = _task_run(database, parent=False)

    await _end(engine, woken)
    await _end(engine, refused, RunErrorCode.invalid_resume)
    await _end(engine, alone)

    assert _rows(database, "SELECT subject, message FROM outbox") == [
        {"subject": "wakes", "message": {"threadId": str(zumi), "runId": woken}}
    ]


async def test_a_message_that_fails_to_publish_holds_up_none_after_it(
    database: Engine, engine: AsyncEngine
):
    _, first = _task_run(database)
    _, second = _task_run(database)
    await _end(engine, first)
    await _end(engine, second)
    tried: list[str] = []

    async def failing_first(message: OutboxMessage) -> bool:
        tried.append(json.loads(message.message)["runId"])
        return len(tried) > 1

    await relay_outbox(engine, failing_first)

    assert tried == [first, second]
    assert _rows(database, "SELECT message->>'runId' AS run FROM outbox") == [
        {"run": first}
    ]


@pytest.mark.nats
async def test_a_wake_left_by_a_crash_before_its_relay_is_relayed_on_the_next_pass(
    database: Engine, engine: AsyncEngine, nats_streams: NatsSettings
):
    zumi, run = _task_run(database)
    await _end(engine, run)
    connection, jetstream = await _jetstream(nats_streams)

    async def unreachable(message: OutboxMessage) -> bool:
        raise Crash

    with pytest.raises(Crash):
        await relay_outbox(engine, unreachable)
    kept = _rows(database, "SELECT subject FROM outbox")
    await relay_outbox(engine, partial(_published, jetstream))
    relayed = await _wakes(jetstream, nats_streams)
    await connection.close()

    assert kept == [{"subject": "wakes"}]
    assert _rows(database, "SELECT id FROM outbox") == []
    assert relayed == [{"threadId": str(zumi), "runId": run}]
    jsonschema.validate(relayed[0], _schema(Subject.wakes))


@pytest.mark.nats
async def test_a_wake_published_before_a_crash_kept_its_row_is_dropped_when_published_again(
    database: Engine, engine: AsyncEngine, nats_streams: NatsSettings
):
    zumi, run = _task_run(database)
    await _end(engine, run)
    connection, jetstream = await _jetstream(nats_streams)

    async def crash_after_publishing(message: OutboxMessage) -> bool:
        await publish(jetstream, message)
        raise Crash

    with pytest.raises(Crash):
        await relay_outbox(engine, crash_after_publishing)
    kept = _rows(database, "SELECT subject FROM outbox")
    await relay_outbox(engine, partial(_published, jetstream))
    relayed = await _wakes(jetstream, nats_streams)
    await connection.close()

    assert kept == [{"subject": "wakes"}]
    assert _rows(database, "SELECT id FROM outbox") == []
    assert relayed == [{"threadId": str(zumi), "runId": run}]


@pytest.mark.nats
async def test_a_refresh_is_relayed_to_the_refreshes_stream(
    database: Engine, engine: AsyncEngine, nats_streams: NatsSettings
):
    refresh = Refresh(user_id=uuid4(), source_id=uuid4()).model_dump(
        mode="json", by_alias=True
    )
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO outbox (subject, message)"
                " VALUES ('refreshes', CAST(:message AS jsonb))"
            ),
            {"message": json.dumps(refresh)},
        )
    connection, jetstream = await _jetstream(nats_streams)

    await relay_outbox(engine, partial(_published, jetstream))
    relayed = await jetstream.get_msg(nats_streams.refreshes_stream, 1)
    await connection.close()

    assert _rows(database, "SELECT id FROM outbox") == []
    assert json.loads(relayed.data or b"") == refresh
