import asyncio
from datetime import UTC, datetime, timedelta
from threading import Thread
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.core.config import get_settings
from src.features.sources.enums import SourceKind
from src.features.sources.repository import (
    create_source_read,
    delete_unread_source,
    list_unread_sources,
)
from src.features.sources.schemas import Snapshot
from src.infrastructure.sources.lines import source_id, text_sha256
from src.jobs import delete_unused_sources
from src.shared.author.enums import Author
from tests.conftest import DATABASE_URL, USER
from tests.features.conftest import _rows
from tests.infrastructure.sources.test_reuse import _run_of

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
                "INSERT INTO research_source_checks (source_id, next_check_at,"
                " check_every) VALUES (:source, now(), interval '7 days')"
            ),
            {"source": source},
        )
        connection.execute(
            text(
                "INSERT INTO outdated_citations (user_id, source_id, next_attempt_at)"
                " VALUES (gen_random_uuid(), :source, now())"
            ),
            {"source": source},
        )
        run = None
        if run_status is not None:
            run = str(uuid4())
            connection.execute(
                text(
                    "WITH thread AS (INSERT INTO threads (user_id, kind)"
                    " VALUES (gen_random_uuid(), 'research') RETURNING id)"
                    " INSERT INTO runs (id, thread_id, client_id,"
                    " finished_at) SELECT :run, id, 'app',"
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


async def test_the_job_deletes_old_uncited_reads_then_the_sources_and_snapshots_left_unread(
    sessions: async_sessionmaker[AsyncSession], database: Engine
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

    assert await delete_unused_sources(sessions, timedelta(days=7))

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
        assert list(reads) == [
            "src_cited0000000",
            "src_recent000000",
            "src_running00000",
        ]
        assert list(sources) == kept
        assert list(snapshots) == kept
        for table in ("research_source_checks", "outdated_citations"):
            assert (
                list(
                    connection.execute(
                        text(
                            "SELECT normalized_address FROM research_sources"
                            f" JOIN {table} ON source_id = id ORDER BY 1"
                        )
                    ).scalars()
                )
                == kept
            )


async def test_a_source_a_run_is_reading_again_is_not_deleted_as_unread(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    run = _run_of(database, USER)
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address)"
                " VALUES (gen_random_uuid(), 'https://ex.com/a', 'https://ex.com/a')"
            )
        )
    deleting: list[bool] = []

    async def delete_unread() -> bool:
        database = get_settings().database
        engine = create_async_engine(
            database.url.get_secret_value(),
            connect_args={
                "options": f"-c search_path={database.schema_name} -c lock_timeout=200"
            },
        )
        try:
            async with async_sessionmaker(engine).begin() as session:
                for source in await list_unread_sources(session):
                    await delete_unread_source(session, source)
            return True
        except DBAPIError:
            return False
        finally:
            await engine.dispose()

    @event.listens_for(sessions.kw["bind"].sync_engine, "after_cursor_execute")
    def delete_after_the_source_is_found(*args: object) -> None:
        statement = args[2]
        if not deleting and str(statement).startswith("SELECT research_sources.id"):
            deleting.append(True)
            done: list[bool] = []
            thread = Thread(target=lambda: done.append(asyncio.run(delete_unread())))
            thread.start()
            thread.join()
            deleting[0] = done[0]

    body = "A line."
    sha = text_sha256(body)
    read = await create_source_read(
        sessions,
        Snapshot(
            snapshot_id=source_id(sha),
            hash=sha,
            kind=SourceKind.page,
            title="A",
            author=None,
            licence=None,
            doi=None,
            text=body,
            page_notes=(),
            ocr_lines=(),
        ),
        run_id=run,
        address="https://ex.com/a",
        normalized_address="https://ex.com/a",
        found_by=Author.agent,
        read_at=datetime.now(UTC),
    )

    assert deleting == [False]
    assert read is not None
    assert _rows(database, "SELECT address FROM research_sources") == [
        {"address": "https://ex.com/a"}
    ]
