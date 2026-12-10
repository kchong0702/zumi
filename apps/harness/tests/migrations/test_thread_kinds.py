import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from src.core.config import get_settings

DATABASE_URL = os.environ.get("ZUMI_HARNESS_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

BEFORE = "028b196ec186"
"""The revision before threads had kinds"""


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """A schema of its own, which the migrations work in and which is dropped after"""
    schema = f"harness_test_{uuid4().hex[:8]}"
    monkeypatch.setenv("ZUMI_HARNESS_DATABASE__URL", DATABASE_URL)
    monkeypatch.setenv("ZUMI_HARNESS_DATABASE__SCHEMA_NAME", schema)
    get_settings.cache_clear()
    engine = create_engine(
        DATABASE_URL, connect_args={"options": f"-c search_path={schema}"}
    )
    yield engine
    with engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    engine.dispose()


@pytest.fixture
def alembic() -> Config:
    """The harness's migrations, without the logging setup of alembic.ini"""
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[2] / "migrations")
    )
    return config


def _sql(database: Engine, query: str, **params: object) -> list[dict[str, object]]:
    with database.begin() as connection:
        result = connection.execute(text(query), params)
        return [dict(row._mapping) for row in result] if result.returns_rows else []


def test_old_threads_become_general_and_their_runs_keep_the_client_that_sent_them(
    database: Engine, alembic: Config
):
    ada, grace = str(uuid4()), str(uuid4())
    command.upgrade(alembic, BEFORE)
    _sql(
        database,
        "INSERT INTO threads (id, agent, client_id, user_id) VALUES"
        " (:ada, 'sothoth', 'zumi-channel', gen_random_uuid()),"
        " (:grace, 'sothoth', 'zumi-api', gen_random_uuid())",
        ada=ada,
        grace=grace,
    )
    _sql(
        database,
        "INSERT INTO runs (id, thread_id, status, input) VALUES"
        " ('run-1', :ada, 'finished', '{}'), ('run-2', :ada, 'finished', '{}'),"
        " ('run-3', :grace, 'finished', '{}')",
        ada=ada,
        grace=grace,
    )

    command.upgrade(alembic, "head")

    assert _sql(
        database, "SELECT id::text, kind, subject FROM threads ORDER BY id"
    ) == [
        {"id": thread, "kind": "general", "subject": None}
        for thread in sorted((ada, grace))
    ]
    assert _sql(database, "SELECT id, client_id FROM runs ORDER BY id") == [
        {"id": "run-1", "client_id": "zumi-channel"},
        {"id": "run-2", "client_id": "zumi-channel"},
        {"id": "run-3", "client_id": "zumi-api"},
    ]
    assert (
        _sql(
            database,
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = 'threads'"
            " AND column_name = 'client_id'",
        )
        == []
    )


def test_one_users_threads_from_two_clients_become_general_and_deep_research(
    database: Engine, alembic: Config
):
    ada = str(uuid4())
    command.upgrade(alembic, BEFORE)
    threads = {
        client: _sql(
            database,
            "INSERT INTO threads (agent, client_id, user_id, created_at)"
            " VALUES ('sothoth', :client, :ada, now() - :age * interval '1 hour')"
            " RETURNING id::text",
            client=client,
            ada=ada,
            age=age,
        )[0]["id"]
        for client, age in (("zumi-api", 1), ("zumi-channel", 2))
    }
    _sql(
        database,
        "INSERT INTO runs (id, thread_id, status, input) VALUES"
        " ('run-1', :channel, 'finished', '{}'), ('run-2', :api, 'finished', '{}')",
        channel=threads["zumi-channel"],
        api=threads["zumi-api"],
    )
    _sql(
        database,
        "INSERT INTO messages (id, thread_id, run_id, role, content) VALUES"
        " (gen_random_uuid(), :channel, 'run-1', 'user', 'Hi from chat'),"
        " (gen_random_uuid(), :api, 'run-2', 'user', 'Hi from the app')",
        channel=threads["zumi-channel"],
        api=threads["zumi-api"],
    )

    command.upgrade(alembic, "head")

    assert _sql(
        database,
        "SELECT threads.id::text, kind, runs.id AS run_id, runs.client_id, content"
        " FROM threads JOIN runs ON runs.thread_id = threads.id"
        " JOIN messages ON messages.run_id = runs.id ORDER BY runs.id",
    ) == [
        {
            "id": threads["zumi-channel"],
            "kind": "general",
            "run_id": "run-1",
            "client_id": "zumi-channel",
            "content": "Hi from chat",
        },
        {
            "id": threads["zumi-api"],
            "kind": "deep_research",
            "run_id": "run-2",
            "client_id": "zumi-api",
            "content": "Hi from the app",
        },
    ]


def test_rolling_back_keeps_each_general_thread_with_runs_for_the_client_that_began_it(
    database: Engine, alembic: Config
):
    ada = str(uuid4())
    command.upgrade(alembic, "head")
    threads = {
        kind: _sql(
            database,
            "INSERT INTO threads (agent, user_id, kind, subject)"
            " VALUES ('sothoth', :ada, :kind, :subject) RETURNING id::text",
            ada=ada,
            kind=kind,
            subject="ai" if kind == "subject" else None,
        )[0]["id"]
        for kind in ("general", "subject", "deep_research")
    }
    _sql(
        database,
        "INSERT INTO threads (agent, user_id, kind) VALUES ('greeter', :ada, 'general')",
        ada=ada,
    )
    _sql(
        database,
        "INSERT INTO runs (id, thread_id, client_id, status, input, created_at) VALUES"
        " ('run-1', :general, 'zumi-channel', 'finished', '{}', now() - interval '1 hour'),"
        " ('run-2', :general, 'zumi-api', 'finished', '{}', now()),"
        " ('run-3', :subject, 'zumi-channel', 'finished', '{}', now()),"
        " ('run-4', :deep_research, 'zumi-api', 'finished', '{}', now())",
        **threads,
    )
    _sql(
        database,
        "INSERT INTO messages (id, thread_id, run_id, role, content) VALUES"
        " (gen_random_uuid(), :general, 'run-1', 'user', 'Hi'),"
        " (gen_random_uuid(), :subject, 'run-3', 'user', 'About AI')",
        **threads,
    )

    command.downgrade(alembic, BEFORE)

    assert _sql(database, "SELECT id::text, agent, client_id FROM threads") == [
        {"id": threads["general"], "agent": "sothoth", "client_id": "zumi-channel"}
    ]
    assert _sql(database, "SELECT id FROM runs ORDER BY id") == [
        {"id": "run-1"},
        {"id": "run-2"},
    ]
    assert _sql(database, "SELECT content FROM messages") == [{"content": "Hi"}]

    command.upgrade(alembic, "head")

    assert _sql(database, "SELECT id::text, kind FROM threads") == [
        {"id": threads["general"], "kind": "general"}
    ]
