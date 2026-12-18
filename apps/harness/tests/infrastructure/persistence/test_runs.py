import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput, RunFinishedEvent, UserMessage
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.agui.events import run_started
from src.core.config import get_settings
from src.infrastructure.persistence import (
    RunEnd,
    RunStatus,
    ThreadKind,
    claim_pending,
    create_engine,
    create_run,
    get_or_create_thread,
    list_deep_research_runs,
    list_run_events,
    update_run_end,
)
from src.infrastructure.sources import pinned
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


async def _pending(engine: AsyncEngine, user_id: UUID | None = None) -> str:
    """A new pending run of greeter on a research thread of its own, of user_id or a
    new user"""
    thread = await get_or_create_thread(
        engine, user_id or uuid4(), ThreadKind.research, None
    )
    turn = RunAgentInput(
        thread_id=str(thread.id),
        run_id=str(uuid4()),
        messages=[UserMessage(id="m", content="Hi")],
    )
    await create_run(
        engine,
        UUID(turn.thread_id),
        "zumi-channel",
        turn,
        "Hi",
        RunStatus.pending,
        "greeter",
        run_started("greeter", turn),
    )
    return turn.run_id


async def _drain(engine: AsyncEngine, owner: str) -> list[str]:
    """Claims pending runs for owner, a few at a time, until none is left"""
    claimed: list[str] = []
    while runs := await claim_pending(engine, owner, [ThreadKind.research], 600, 3):
        claimed += [run.id for run in runs]
    return claimed


async def test_of_two_processes_claiming_at_once_each_pending_run_goes_to_one(
    engine: AsyncEngine, database: Engine
):
    runs = [await _pending(engine) for _ in range(40)]
    other = create_engine(get_settings().database, 2)

    try:
        first, second = await asyncio.gather(_drain(engine, "a"), _drain(other, "b"))
    finally:
        await other.dispose()

    assert not set(first) & set(second)
    assert sorted(first + second) == sorted(runs)
    assert first
    assert second
    with database.connect() as connection:
        owners = dict(
            connection.execute(text("SELECT run_id, owner FROM run_owners"))
            .tuples()
            .all()
        )
    assert {run: owners[run] for run in first} == dict.fromkeys(first, "a")
    assert {run: owners[run] for run in second} == dict.fromkeys(second, "b")


async def test_a_claim_takes_the_oldest_pending_runs_first(engine: AsyncEngine):
    runs = [await _pending(engine) for _ in range(3)]

    claimed = await claim_pending(engine, "a", [ThreadKind.research], 600, 2)

    assert {run.id for run in claimed} == set(runs[:2])


async def test_a_run_pending_past_the_timeout_is_not_claimed(
    engine: AsyncEngine, database: Engine
):
    await _pending(engine)
    with database.begin() as connection:
        connection.execute(
            text("UPDATE runs SET created_at = now() - interval '11 minutes'")
        )

    assert await claim_pending(engine, "a", [ThreadKind.research], 600, 2) == []


async def test_a_process_that_lost_its_run_to_a_takeover_cannot_end_it(
    engine: AsyncEngine, database: Engine
):
    run_id = await _pending(engine)
    await claim_pending(engine, "a", [ThreadKind.research], 600, 1)
    end = RunEnd(
        status=RunStatus.finished,
        error_code=None,
        error=None,
        event=RunFinishedEvent(thread_id="thread", run_id=run_id),
        first_token_at=None,
        finished_at=datetime.now(UTC),
        answer="",
        model_usage=[],
        tool_usage=[],
    )

    with database.connect() as takeover:
        taker = takeover.execute(text("SELECT pg_backend_pid()")).scalar_one()
        takeover.execute(
            text("UPDATE runs SET attempts = attempts + 1 WHERE id = :run"),
            {"run": run_id},
        )
        takeover.execute(
            text("UPDATE run_owners SET owner = 'b' WHERE run_id = :run"),
            {"run": run_id},
        )
        async with engine.connect() as connection:
            ending = asyncio.create_task(
                update_run_end(
                    connection, run_id, "a", "greeter", end, timedelta(days=7), pinned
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
            text("SELECT status, owner FROM runs JOIN run_owners ON run_id = runs.id")
        ).tuples().all() == [("running", "b")]


async def test_deep_research_waiting_to_start_is_listed_as_pending(
    engine: AsyncEngine,
):
    user_id = uuid4()
    run_id = await _pending(engine, user_id)

    [listed] = await list_deep_research_runs(engine, [ThreadKind.research], user_id)

    assert (listed.run_id, listed.status, listed.question) == (run_id, "pending", "Hi")


def test_a_message_must_be_on_its_runs_thread(database: Engine, run_id: str):
    with database.begin() as connection:
        other = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) VALUES (:user, 'research')"
                " RETURNING id"
            ),
            {"user": str(uuid4())},
        ).scalar_one()

    with (
        pytest.raises(IntegrityError, match="fk_messages_run_id_thread_id_runs"),
        database.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO messages (id, thread_id, run_id, role, content)"
                " VALUES (:id, :thread, :run, 'user', 'Hi')"
            ),
            {"id": str(uuid4()), "thread": other, "run": run_id},
        )


def test_an_events_type_is_the_one_its_json_holds(database: Engine, run_id: str):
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
        ("source_refresh", None, True),
        ("research", None, False),
    ],
)
async def test_a_user_has_one_thread_of_each_kind_and_subject_but_research(
    engine: AsyncEngine, kind: str, subject: str | None, unique: bool
):
    user_id = uuid4()

    made = {
        (await get_or_create_thread(engine, user_id, ThreadKind(kind), subject)).id
        for _ in "ab"
    }

    assert (len(made) == 1) == unique


async def test_a_runs_end_marks_cited_the_reads_its_events_and_quizzes_cite_and_checks_their_unpinned_sources(
    engine: AsyncEngine, database: Engine
):
    run = await _pending(engine)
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

    async with engine.connect() as connection:
        await update_run_end(
            connection,
            run,
            None,
            "greeter",
            RunEnd(
                status=RunStatus.finished,
                error_code=None,
                error=None,
                event=RunFinishedEvent(thread_id="t", run_id=run),
                first_token_at=None,
                finished_at=datetime.now(UTC),
                answer="",
                model_usage=[],
                tool_usage=[],
            ),
            timedelta(days=7),
            lambda address: address == "src_cccccccccccc",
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
            ("src_eeeeeeeeeeee", True),
        ]
        assert connection.execute(
            text(
                "SELECT normalized_address, every, state, next_run_at - now() > "
                "interval '6 days' AS later FROM scheduled_jobs JOIN research_sources "
                "ON subject = id::text WHERE kind = 'check_research_source' "
                "ORDER BY normalized_address"
            )
        ).all() == [
            (address, timedelta(days=7), {}, True)
            for address in ("src_aaaaaaaaaaaa", "src_eeeeeeeeeeee")
        ]
    _, events = await list_run_events(engine, run, 0)
    assert [json.loads(event.data)["type"] for event in events] == [
        "RUN_STARTED",
        "RUN_FINISHED",
    ]
