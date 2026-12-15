import httpx
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.app import create_app
from src.app.container import Container
from src.core.config import SourceRefreshSettings, SourcesSettings
from src.infrastructure.sources import SourceChecker
from tests.conftest import DATABASE_URL, Realm
from tests.infrastructure.sources.test_refresh import NEW, OLD, Site, _cite

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _client(site: Site) -> TestClient:
    container = Container()
    container.source_checker.override(
        providers.Singleton(
            SourceChecker,
            engine=container.engine,
            sources=SourcesSettings(),
            settings=SourceRefreshSettings(),
            transport=httpx.MockTransport(site),
            captions=providers.Object(None),
        )
    )
    return TestClient(create_app(container))


async def test_a_check_of_a_changed_source_makes_it_due_a_refresh(
    realm: Realm, engine: AsyncEngine, run_id: str
):
    site = Site(OLD)
    source_id = await _cite(engine, run_id, site)
    site.page = NEW
    client = _client(site)

    checked = client.post(f"/sources/{source_id}/check", headers=realm.headers())
    due = client.get("/sources/due", headers=realm.headers())

    assert checked.status_code == 200
    assert checked.json()["status"] == "changed"
    assert checked.json()["decidedBy"] == "text"
    assert checked.json()["changedTo"] not in (None, source_id)
    assert [(item["sourceId"], item["status"]) for item in due.json()] == [
        (source_id, "changed")
    ]


async def test_only_the_callers_kept_snapshots_can_be_checked(
    realm: Realm, engine: AsyncEngine, run_id: str
):
    source_id = await _cite(engine, run_id, Site(OLD))
    client = _client(Site(OLD))

    other = client.post(
        f"/sources/{source_id}/check",
        headers=realm.headers(sub="0b6c3a1e-2d4f-4e5a-8b7c-9d0e1f2a3b4c"),
    )
    unsigned = client.post(f"/sources/{source_id}/check")

    assert other.status_code == 404
    assert unsigned.status_code == 401
