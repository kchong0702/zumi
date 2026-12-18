from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence import delete_uncited_reads
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _read(
    database: Engine,
    snapshot: str,
    run_status: str | None,
    ended_days_ago: int = 0,
    cited: bool = False,
) -> None:
    """A read of a new source's first version, a new snapshot, with the source's check
    and a retry, by a new run with run_status, ended ended_days_ago, or by no run when
    run_status is none"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text)"
                " VALUES (:id, :id, 'page', 'A line.')"
            ),
            {"id": snapshot},
        )
        source = connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address)"
                " VALUES (gen_random_uuid(), :id, :id) RETURNING id"
            ),
            {"id": snapshot},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, snapshot_id)"
                " VALUES (:source, 1, :id)"
            ),
            {"source": source, "id": snapshot},
        )
        connection.execute(
            text(
                "INSERT INTO scheduled_jobs (kind, subject, next_run_at, every)"
                " VALUES ('check_research_source', :source, now(), interval '7 days'),"
                " ('retry_research_refresh', :retry, now(), interval '1 day')"
            ),
            {"source": str(source), "retry": f"{uuid4()}:{source}"},
        )
        run = None
        if run_status is not None:
            run = str(uuid4())
            connection.execute(
                text(
                    "WITH thread AS (INSERT INTO threads (user_id, kind)"
                    " VALUES (gen_random_uuid(), 'research') RETURNING id)"
                    " INSERT INTO runs (id, thread_id, client_id, status, input,"
                    " finished_at) SELECT :run, id, 'app', :status, '{}',"
                    " CASE WHEN :status = 'running' THEN NULL"
                    " ELSE now() - make_interval(days => :days) END FROM thread"
                ),
                {"run": run, "status": run_status, "days": ended_days_ago},
            )
        connection.execute(
            text(
                "INSERT INTO research_reads (run_id, source_id, version, found_by,"
                " cited) VALUES (:run, :source, 1, 'agent', :cited)"
            ),
            {"run": run, "source": source, "cited": cited},
        )


async def test_the_sweep_deletes_old_uncited_reads_then_the_sources_and_snapshots_left_unread(
    engine: AsyncEngine, database: Engine
):
    _read(database, "src_old000000000", "finished", ended_days_ago=8)
    _read(database, "src_recent000000", "finished", ended_days_ago=1)
    _read(database, "src_runless00000", None)
    _read(database, "src_running00000", "running")
    _read(database, "src_cited0000000", "finished", ended_days_ago=8, cited=True)
    _read(database, "src_quizzed00000", "error", ended_days_ago=8)
    quiz = uuid4()
    with database.begin() as connection:
        for statement in (
            (
                "INSERT INTO quizzes (id, user_id, topic, type)"
                " VALUES (:quiz, gen_random_uuid(), 'Pods', 'quick')"
            ),
            (
                "INSERT INTO quiz_questions (quiz_id, question_number, format, question)"
                " VALUES (:quiz, 1, 'multiple_choice', 'What runs?')"
            ),
            (
                "INSERT INTO quiz_citations (quiz_id, question_number, source_id,"
                " version, line_start, line_end) SELECT :quiz, 1, id, 1, 1, 1"
                " FROM research_sources WHERE normalized_address = 'src_quizzed00000'"
            ),
        ):
            connection.execute(text(statement), {"quiz": quiz})

    async with engine.begin() as connection:
        await delete_uncited_reads(connection, timedelta(days=7))

    kept = [
        "src_cited0000000",
        "src_quizzed00000",
        "src_recent000000",
        "src_running00000",
    ]
    with database.connect() as connection:
        reads = connection.execute(
            text(
                "SELECT normalized_address FROM research_reads JOIN research_sources"
                " ON research_sources.id = source_id ORDER BY normalized_address"
            )
        ).scalars()
        sources = connection.execute(
            text("SELECT normalized_address FROM research_sources ORDER BY 1")
        ).scalars()
        snapshots = connection.execute(
            text("SELECT id FROM research_snapshots ORDER BY id")
        ).scalars()
        jobs = connection.execute(
            text(
                "SELECT kind, normalized_address FROM scheduled_jobs"
                " JOIN research_sources ON id::text = split_part(subject, ':', 2)"
                " OR id::text = subject ORDER BY 2, 1"
            )
        ).all()
        assert list(reads) == [
            "src_cited0000000",
            "src_recent000000",
            "src_running00000",
        ]
        assert list(sources) == kept
        assert list(snapshots) == kept
        assert jobs == [
            (kind, address)
            for address in kept
            for kind in ("check_research_source", "retry_research_refresh")
        ]
        assert connection.execute(
            text("SELECT count(*) FROM scheduled_jobs")
        ).scalar() == 2 * len(kept)
