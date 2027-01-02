from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput, UserMessage
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.features.runs.repository import create_or_update_run
from src.features.runs.schemas import RunInputWrite
from src.features.sources.repository import (
    create_research_source_checks,
    update_cited_reads,
)
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import get_or_create_thread
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


async def _run(sessions: async_sessionmaker[AsyncSession], **props: object) -> UUID:
    """A new run on a research thread of a new user, with forwardedProps props"""
    thread = await get_or_create_thread(sessions, uuid4(), ThreadKind.research, None)
    run_id = uuid7()
    await create_or_update_run(
        sessions,
        RunInputWrite(
            turn=RunAgentInput(
                thread_id=str(thread.id),
                run_id=str(run_id),
                state={},
                messages=[UserMessage(id=str(run_id), content="Hi")],
                tools=[],
                context=[],
                forwarded_props=props,
            ),
            user_id=thread.user_id,
            client_id="zumi-channel",
            user_content="Hi",
            registered=False,
        ),
    )
    return run_id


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
                " VALUES (:id, :thread, :run, 'user', '\"Hi\"')"
            ),
            {"id": str(uuid4()), "thread": other, "run": run_id},
        )


@pytest.mark.parametrize(("source", "scheduled"), [("schedule", True), ("real", False)])
async def test_a_run_a_due_job_sent_is_kept_as_scheduled(
    sessions: async_sessionmaker[AsyncSession],
    database: Engine,
    source: str,
    scheduled: bool,
):
    run_id = await _run(sessions, source=source)

    with database.connect() as connection:
        kept = connection.execute(
            text("SELECT scheduled FROM runs WHERE id = :id"), {"id": run_id}
        ).scalar_one()

    assert kept == scheduled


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


async def test_marking_cited_marks_only_the_runs_reads_of_those_snapshots_and_checks_their_unpinned_sources(
    sessions: async_sessionmaker[AsyncSession], database: Engine
):
    run = await _run(sessions)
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
    await update_cited_reads(
        sessions, run, ["src_aaaaaaaaaaaa", "src_dddddddddddd", "src_cccccccccccc"]
    )

    async def record_cited(session: AsyncSession, run_id: UUID) -> None:
        """Has what the run cited checked, with src_cccccccccccc pinned"""
        await create_research_source_checks(
            session,
            run_id,
            timedelta(days=7),
            lambda address: address == "src_cccccccccccc",
        )

    async with sessions.begin() as session:
        await record_cited(session, run)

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
