from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from src.app.app import create_app
from src.app.container import Container
from tests.conftest import DATABASE_URL, Realm

DEFAULTS = {
    "followUp": "queue",
    "approvals": "auto",
    "capabilitiesOff": [],
    "runLimit": 1.0,
    "dailyLimit": 5.0,
}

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

    assert default.json() == DEFAULTS
    assert saved.json() == read.json() == DEFAULTS | {"followUp": "steer"}
    assert another.json() == DEFAULTS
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

    assert saved.json() == DEFAULTS | {
        "followUp": "steer",
        "approvals": "always_approve",
    }
    assert refused.status_code == 422


def test_switches_and_limits_are_kept_until_they_are_changed(
    database: Engine, realm: Realm
):
    chosen = {
        "capabilitiesOff": ["research", "google-calendar"],
        "runLimit": 0.25,
        "dailyLimit": 2.0,
    }

    with TestClient(create_app(Container())) as client:
        client.put("/preferences", headers=realm.headers(), json=chosen)
        client.put("/preferences", headers=realm.headers(), json={"followUp": "steer"})
        kept = client.get("/preferences", headers=realm.headers())
        on_again = client.put(
            "/preferences", headers=realm.headers(), json={"capabilitiesOff": []}
        )

    assert kept.json() == DEFAULTS | chosen | {"followUp": "steer"}
    assert on_again.json() == kept.json() | {"capabilitiesOff": []}


@pytest.mark.parametrize(
    "body",
    [
        '{"runLimit": 0}',
        '{"dailyLimit": -1}',
        '{"dailyLimit": null}',
        '{"capabilitiesOff": [""]}',
        '{"maxTokens": 1000}',
    ],
)
def test_a_preference_that_makes_no_sense_is_refused(
    database: Engine, realm: Realm, body: str
):
    with TestClient(create_app(Container())) as client:
        refused = client.put(
            "/preferences",
            headers={**realm.headers(), "Content-Type": "application/json"},
            content=body,
        )
        kept = client.get("/preferences", headers=realm.headers())

    assert refused.status_code == 422
    assert kept.json() == DEFAULTS
