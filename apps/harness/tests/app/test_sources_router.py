from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from src.app.app import create_app
from src.app.container import Container
from tests.conftest import DATABASE_URL, USER, Realm

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _run(database: Engine, user: str) -> str:
    """A finished run of user's"""
    run = str(uuid4())
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH thread AS (INSERT INTO threads (user_id, kind) "
                "VALUES (:user, 'research') RETURNING id) "
                "INSERT INTO runs (id, thread_id, client_id, status, input) "
                "SELECT :run, id, 'zumi-channel', 'success', '{}' FROM thread"
            ),
            {"user": user, "run": run},
        )
    return run


def _source(database: Engine, snapshot: str, kind: str, author: str | None) -> UUID:
    """A source whose first version, fetched on December 1, is a new snapshot"""
    source = uuid4()
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, title, author, "
                "licence) VALUES (:snapshot, :snapshot, :kind, 'Pods', :author, "
                ":licence)"
            ),
            {
                "snapshot": snapshot,
                "kind": kind,
                "author": author,
                "licence": author and "CC BY 4.0",
            },
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address) "
                "VALUES (:id, :address, :address)"
            ),
            {"id": source, "address": f"https://example.org/{snapshot}"},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, "
                "snapshot_id, fetched_at) VALUES (:id, 1, :snapshot, '2026-12-01Z')"
            ),
            {"id": source, "snapshot": snapshot},
        )
    return source


def _read(
    database: Engine, run: str, source: UUID, found_by: str, file_id: str | None
) -> None:
    """run reading source now"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_reads (run_id, source_id, version, found_by, "
                "file_id) VALUES (:run, :source, 1, :found_by, :file_id)"
            ),
            {
                "run": run,
                "source": source,
                "found_by": found_by,
                "file_id": file_id,
            },
        )


def _checked(database: Engine, source: UUID, status: str) -> None:
    """The check of source on December 8 that found status"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_source_checks (source_id, next_check_at, "
                "check_every, last_checked_at, status) VALUES (:source, now(), "
                "'1 day', '2026-12-08Z', :status)"
            ),
            {"source": source, "status": status},
        )


def test_a_user_sees_their_own_sources_with_when_each_was_fetched_and_checked(
    database: Engine, realm: Realm
):
    mine, later, theirs = (
        _run(database, USER),
        _run(database, USER),
        _run(database, str(uuid4())),
    )
    page = _source(database, "src_aaaaaaaaaaaa", "page", None)
    image = _source(database, "img_bbbbbbbbbbbb", "image", "Ada")
    gone = _source(database, "src_cccccccccccc", "pdf", None)
    private = _source(database, "src_dddddddddddd", "pdf", None)
    _read(database, mine, page, "agent", "1" * 64)
    _read(database, later, page, "user", "2" * 64)
    _read(database, _run(database, USER), page, "agent", None)
    _read(database, theirs, page, "agent", "3" * 64)
    _read(database, mine, image, "agent", None)
    _read(database, mine, gone, "agent", None)
    _read(database, theirs, private, "user", "4" * 64)
    _checked(database, page, "unchanged")
    _checked(database, gone, "unreadable")

    with TestClient(create_app(Container())) as client:
        answer = client.get(
            "/sources",
            params={
                "id": [
                    "src_aaaaaaaaaaaa",
                    "img_bbbbbbbbbbbb",
                    "src_cccccccccccc",
                    "src_dddddddddddd",
                ]
            },
            headers=realm.headers(),
        )
        anonymous = client.get("/sources", params={"id": "src_aaaaaaaaaaaa"})

    found = {source["id"]: source for source in answer.json()}
    assert set(found) == {"src_aaaaaaaaaaaa", "img_bbbbbbbbbbbb", "src_cccccccccccc"}
    assert found["src_aaaaaaaaaaaa"] == {
        "id": "src_aaaaaaaaaaaa",
        "kind": "page",
        "title": "Pods",
        "address": "https://example.org/src_aaaaaaaaaaaa",
        "author": None,
        "licence": None,
        "foundBy": "user",
        "fetchedAt": "2026-12-01T00:00:00Z",
        "checkedAt": "2026-12-08T00:00:00Z",
        "fileId": "2" * 64,
    }
    assert found["img_bbbbbbbbbbbb"]["author"] == "Ada"
    assert found["img_bbbbbbbbbbbb"]["licence"] == "CC BY 4.0"
    assert found["src_cccccccccccc"]["checkedAt"] is None
    assert anonymous.status_code == 401
