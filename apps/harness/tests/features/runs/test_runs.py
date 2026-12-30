import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput, RunFinishedEvent, UserMessage
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.app.agui.events import run_queued, run_started
from src.core.config import get_settings
from src.db import create_engine
from src.features.runs.enums import Delivery, RunStatus
from src.features.runs.repository import (
    create_run,
    get_latest_run,
    lease_pending,
    update_run_end,
)
from src.features.runs.schemas import RunResult
from src.features.sources.repository import (
    create_research_source_checks,
    update_cited_reads,
)
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import (
    get_or_create_thread,
    list_deep_research_progress,
)
from src.infrastructure.sources import record_cited_sources
from tests.conftest import DATABASE_URL, event_stream_on

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


async def _pending(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID | None = None,
    thread_id: UUID | None = None,
    queued: Delivery | None = None,
) -> UUID:
    """A new pending run of greeter on a research thread of its own, of user_id or a
    new user, or on thread_id, queued for delivery behind its runs when given"""
    thread = await get_or_create_thread(
        sessions, user_id or uuid4(), ThreadKind.research, None, None, thread_id
    )
    run_id = uuid7()
    turn = RunAgentInput(
        thread_id=str(thread.id),
        run_id=str(run_id),
        messages=[UserMessage(id="m", content="Hi")],
    )
    await create_run(
        sessions,
        event_stream_on(sessions),
        UUID(turn.thread_id),
        "zumi-channel",
        turn,
        "Hi",
        RunStatus.pending,
        "greeter",
        run_started("greeter", turn),
        None,
        None if queued is None else run_queued("greeter", queued),
        queued or Delivery.queue,
    )
    return run_id


async def _drain(sessions: async_sessionmaker[AsyncSession], owner: str) -> list[UUID]:
    """Leases pending runs for owner, a few at a time, until none is left"""
    leased: list[UUID] = []
    while runs := await lease_pending(sessions, owner, [ThreadKind.research], 600, 3):
        leased += [run.id for run in runs]
    return leased


async def test_of_two_processes_leasing_at_once_each_pending_run_goes_to_one(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    runs = [await _pending(sessions) for _ in range(40)]
    other = create_engine(get_settings().database)

    try:
        first, second = await asyncio.gather(
            _drain(sessions, "a"), _drain(async_sessionmaker(other), "b")
        )
    finally:
        await other.dispose()

    assert not set(first) & set(second)
    assert sorted(first + second) == sorted(runs)
    assert first
    assert second
    with database.connect() as connection:
        owners = dict(
            connection.execute(text("SELECT id, owner FROM runs")).tuples().all()
        )
    assert {run: owners[run] for run in first} == dict.fromkeys(first, "a")
    assert {run: owners[run] for run in second} == dict.fromkeys(second, "b")


async def test_a_lease_takes_the_oldest_pending_runs_first(
    sessions: async_sessionmaker[AsyncSession],
):
    runs = [await _pending(sessions) for _ in range(3)]

    leased = await lease_pending(sessions, "a", [ThreadKind.research], 600, 2)

    assert {run.id for run in leased} == set(runs[:2])


async def test_a_run_pending_past_the_timeout_is_not_leased(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    await _pending(sessions)
    with database.begin() as connection:
        connection.execute(
            text("UPDATE runs SET created_at = now() - interval '11 minutes'")
        )

    assert await lease_pending(sessions, "a", [ThreadKind.research], 600, 2) == []


async def test_a_process_that_lost_its_run_to_a_takeover_cannot_end_it(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    run_id = await _pending(sessions)
    await lease_pending(sessions, "a", [ThreadKind.research], 600, 1)
    result = RunResult(
        status=RunStatus.finished,
        error_code=None,
        error=None,
        event=RunFinishedEvent(thread_id="thread", run_id=str(run_id)),
        first_token_at=None,
        finished_at=datetime.now(UTC),
        answer="",
    )

    with database.connect() as takeover:
        taker = takeover.execute(text("SELECT pg_backend_pid()")).scalar_one()
        takeover.execute(
            text("UPDATE runs SET attempts = attempts + 1 WHERE id = :run"),
            {"run": run_id},
        )
        takeover.execute(
            text("UPDATE runs SET owner = 'b' WHERE id = :run"),
            {"run": run_id},
        )
        async with sessions() as session:
            ending = asyncio.create_task(
                update_run_end(
                    session,
                    event_stream_on(sessions),
                    run_id,
                    "a",
                    "greeter",
                    result,
                    partial(record_cited_sources, 7),
                )
            )
            while True:
                await asyncio.sleep(0.01)
                with database.connect() as watcher:
                    if watcher.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity"
                            " WHERE :taker = ANY(pg_blocking_pids(pid))"
                        ),
                        {"taker": taker},
                    ).scalar_one():
                        break
            takeover.commit()
            ended = await ending

    assert ended is None
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT status, owner FROM runs")
        ).tuples().all() == [("running", "b")]


async def test_deep_research_waiting_to_start_is_listed_as_pending(
    sessions: async_sessionmaker[AsyncSession],
):
    user_id = uuid4()
    run_id = await _pending(sessions, user_id)

    [listed] = await list_deep_research_progress(sessions, user_id)

    assert (listed.run_id, listed.status, listed.question) == (run_id, "pending", "Hi")


async def test_a_queued_run_that_never_started_is_not_its_threads_latest_nor_wakes(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    user_id = uuid4()
    parent = await get_or_create_thread(sessions, user_id, ThreadKind.general, None)
    thread = await get_or_create_thread(
        sessions, user_id, ThreadKind.research, None, parent.id
    )
    running = await _pending(sessions, user_id, thread.id)
    await lease_pending(sessions, "a", [ThreadKind.research], 600, 1)
    kept = await _pending(sessions, user_id, thread.id, Delivery.queue)
    cancelled = await _pending(sessions, user_id, thread.id, Delivery.queue)
    async with sessions() as session:
        await update_run_end(
            session,
            event_stream_on(sessions),
            cancelled,
            None,
            "greeter",
            RunResult(
                status=RunStatus.cancelled,
                error_code=None,
                error=None,
                event=RunFinishedEvent(thread_id=str(thread.id), run_id=str(cancelled)),
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
            ),
            partial(record_cited_sources, 7),
        )

    latest = await get_latest_run(sessions, thread.id)
    [listed] = await list_deep_research_progress(sessions, user_id)

    assert (latest.id, latest.status) == (running, RunStatus.running)
    assert (listed.run_id, listed.status) == (running, "running")
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT id, status FROM runs WHERE id <> :running ORDER BY id"),
            {"running": running},
        ).tuples().all() == sorted([(kept, "queued"), (cancelled, "cancelled")])
        assert connection.execute(text("SELECT count(*) FROM outbox")).scalar() == 0


def test_a_message_must_be_on_its_runs_thread(database: Engine, run_id: UUID):
    with database.begin() as connection:
        other = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) VALUES (:user, 'research')"
                " RETURNING id"
            ),
            {"user": str(uuid4())},
        ).scalar_one()

    with (
        pytest.raises(IntegrityError, match="fk_messages_run_id_runs"),
        database.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO messages (id, thread_id, run_id, role, content)"
                " VALUES (:id, :thread, :run, 'user', 'Hi')"
            ),
            {"id": str(uuid4()), "thread": other, "run": run_id},
        )


def test_an_events_type_is_the_one_its_json_holds(database: Engine, run_id: UUID):
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO run_events (run_id, agent, event)"
                " VALUES (:run, 'zumi', '{\"type\": \"RUN_STARTED\"}')"
            ),
            {"run": run_id},
        )

    with database.connect() as connection:
        assert connection.execute(text("SELECT type FROM run_events")).scalar() == (
            "RUN_STARTED"
        )


@pytest.mark.parametrize(
    ("kind", "subject", "unique"),
    [
        ("general", None, True),
        ("note", "ai", True),
        ("background", "source_refresh", True),
        ("research", None, False),
    ],
)
async def test_a_user_has_one_thread_of_each_kind_and_subject_but_research(
    sessions: async_sessionmaker[AsyncSession],
    kind: str,
    subject: str | None,
    unique: bool,
):
    user_id = uuid4()

    made = {
        (await get_or_create_thread(sessions, user_id, ThreadKind(kind), subject)).id
        for _ in "ab"
    }

    assert (len(made) == 1) == unique


async def test_a_runs_end_marks_cited_the_reads_its_events_cite_not_its_quizzes_and_checks_their_unpinned_sources(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    run = await _pending(sessions)
    quiz = uuid4()
    with database.begin() as connection:
        for snapshot in (
            "src_aaaaaaaaaaaa",
            "src_bbbbbbbbbbbb",
            "src_cccccccccccc",
            "src_eeeeeeeeeeee",
        ):
            connection.execute(
                text(
                    "INSERT INTO research_snapshots (id, hash, kind, text) "
                    "VALUES (:id, :id, 'page', 'A line.')"
                ),
                {"id": snapshot},
            )
            connection.execute(
                text(
                    "INSERT INTO research_sources (id, normalized_address, address) "
                    "VALUES (gen_random_uuid(), :id, :id)"
                ),
                {"id": snapshot},
            )
            connection.execute(
                text(
                    "INSERT INTO research_source_versions (source_id, version, "
                    "snapshot_id) SELECT id, 1, :id FROM research_sources "
                    "WHERE normalized_address = :id"
                ),
                {"id": snapshot},
            )
            connection.execute(
                text(
                    "INSERT INTO research_reads (run_id, source_id, version, "
                    "found_by) SELECT :run, id, 1, 'agent' FROM research_sources "
                    "WHERE normalized_address = :id"
                ),
                {"run": run, "id": snapshot},
            )
        connection.execute(
            text(
                "INSERT INTO quizzes (id, user_id, run_id, topic, type) "
                "VALUES (:quiz, gen_random_uuid(), :run, 'Pods', 'quick')"
            ),
            {"quiz": quiz, "run": run},
        )
        connection.execute(
            text(
                "INSERT INTO quiz_questions (quiz_id, question_number, format, "
                "question) VALUES (:quiz, 1, 'multiple_choice', 'What runs?')"
            ),
            {"quiz": quiz},
        )
        connection.execute(
            text(
                "INSERT INTO quiz_citations (quiz_id, question_number, source_id, "
                "version, line_start, line_end) SELECT :quiz, 1, id, 1, 1, 1 "
                "FROM research_sources WHERE normalized_address = 'src_eeeeeeeeeeee'"
            ),
            {"quiz": quiz},
        )
        connection.execute(
            text(
                "INSERT INTO run_events (run_id, agent, event) VALUES (:run, 'sothoth', "
                '\'{"type": "CUSTOM", "name": "sources_cited", '
                '"value": ["src_aaaaaaaaaaaa", "src_dddddddddddd"]}\'), '
                '(:run, \'sothoth\', \'{"type": "CUSTOM", '
                '"name": "sources_cited", "value": ["src_cccccccccccc"]}\')'
            ),
            {"run": run},
        )

    async def record_cited(session: AsyncSession, run_id: UUID) -> None:
        """Records what the run cited, with src_cccccccccccc pinned"""
        await update_cited_reads(session, run_id)
        await create_research_source_checks(
            session,
            run_id,
            timedelta(days=7),
            lambda address: address == "src_cccccccccccc",
        )

    async with sessions() as session:
        await update_run_end(
            session,
            event_stream_on(sessions),
            run,
            None,
            "greeter",
            RunResult(
                status=RunStatus.finished,
                error_code=None,
                error=None,
                event=RunFinishedEvent(thread_id="t", run_id=str(run)),
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
            ),
            record_cited,
        )

    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT snapshot_id, cited FROM research_reads "
                "JOIN research_source_versions USING (source_id, version) "
                "ORDER BY snapshot_id"
            )
        ).all() == [
            ("src_aaaaaaaaaaaa", True),
            ("src_bbbbbbbbbbbb", False),
            ("src_cccccccccccc", True),
            ("src_eeeeeeeeeeee", False),
        ]
        assert connection.execute(
            text(
                "SELECT normalized_address, check_every, status, next_check_at - now() "
                "> interval '6 days' AS later FROM research_source_checks "
                "JOIN research_sources ON source_id = id ORDER BY normalized_address"
            )
        ).all() == [("src_aaaaaaaaaaaa", timedelta(days=7), None, True)]
    events = [event async for event in event_stream_on(sessions).read(run, 0)]
    assert [json.loads(event.data)["type"] for event in events] == [
        "RUN_STARTED",
        "RUN_FINISHED",
    ]
