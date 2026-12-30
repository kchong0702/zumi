from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import Engine

from src.app.container import Container
from src.features.approvals.service import ApprovalService
from src.jobs import release_expired_pauses
from tests.agents.zumi import test_approvals, test_zumi
from tests.agents.zumi.test_approvals import EMAIL, _app, _send, _statuses
from tests.agents.zumi.test_zumi import McpServer, _queued, _run
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel
from tests.features.conftest import _text

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

api = test_zumi.api
mail_mcp = test_approvals.mail_mcp


def _release(
    client: TestClient, container: Container, expires_after: timedelta
) -> None:
    """Runs the job with cards that expire expires_after after their run ended"""
    app = cast(FastAPI, client.app)
    client.portal.call(
        release_expired_pauses,
        app.state.runner.runtime,
        ApprovalService(
            container.sessions(),
            app.state.runner,
            lambda: app.state.checkpointer,
            expires_after,
        ),
        expires_after,
    )


def test_a_card_nobody_answered_in_time_lets_the_run_queued_behind_it_start(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sunny.")])
    due_run = str(uuid4())
    client, container = _app(zumi)

    with client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email Ali I'm late")
        due = pool.submit(
            _run, client, realm, "Tell me the weather", due_run, source="schedule"
        )
        _queued(client, realm, due_run)
        _release(client, container, timedelta(days=1))
        waiting = _statuses(client, realm)
        _queued(client, realm, due_run)
        _release(client, container, timedelta(microseconds=1))
        told = due.result(10)
        expired = _statuses(client, realm)

    assert (waiting, expired) == (["waiting"], ["expired"])
    assert _text(told) == "Sunny."
    assert mail_mcp.ran == []
