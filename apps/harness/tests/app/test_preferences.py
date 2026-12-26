from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from src.app.app import create_app
from src.app.container import Container
from tests.conftest import DATABASE_URL, Realm

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def test_a_users_follow_up_is_queue_until_they_set_it_and_is_theirs_alone(
    database: Engine, realm: Realm
):
    with TestClient(create_app(Container())) as client:
        default = client.get("/preferences", headers=realm.headers())
        saved = client.put(
            "/preferences", headers=realm.headers(), json={"followUp": "steer"}
        )
        read = client.get("/preferences", headers=realm.headers())
        another = client.get("/preferences", headers=realm.headers(sub=str(uuid4())))
        refused = client.put(
            "/preferences", headers=realm.headers(), json={"followUp": "now"}
        )
        anonymous = client.get("/preferences")

    assert default.json() == {"followUp": "queue", "approvals": "auto"}
    assert saved.json() == read.json() == {"followUp": "steer", "approvals": "auto"}
    assert another.json() == {"followUp": "queue", "approvals": "auto"}
    assert refused.status_code == 422
    assert anonymous.status_code == 401


def test_saving_when_zumi_asks_first_leaves_the_other_preferences_as_they_are(
    database: Engine, realm: Realm
):
    with TestClient(create_app(Container())) as client:
        client.put("/preferences", headers=realm.headers(), json={"followUp": "steer"})
        saved = client.put(
            "/preferences",
            headers=realm.headers(),
            json={"approvals": "always_approve"},
        )
        refused = client.put(
            "/preferences", headers=realm.headers(), json={"approvals": "never"}
        )

    assert saved.json() == {"followUp": "steer", "approvals": "always_approve"}
    assert refused.status_code == 422
