import json
from uuid import uuid4

import mlflow
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import Engine

from tests.app.agui.test_router import _app, _run
from tests.conftest import DATABASE_URL, USER, Realm, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _trace(run_id: str) -> mlflow.entities.Trace:
    mlflow.flush_trace_async_logging()
    found = mlflow.search_traces(
        filter_string=f"trace.client_request_id = '{run_id}'", return_type="list"
    )
    assert len(found) == 1
    return found[0]


def test_a_run_is_traced_in_mlflow_with_its_user_thread_mode_and_source(
    database: Engine, realm: Realm, mlflow_experiment: str
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        events = _run(client, realm, "Hi, I'm Ada", run_id)

    trace = _trace(run_id)
    assert trace.info.experiment_id == (
        mlflow.get_experiment_by_name(mlflow_experiment).experiment_id
    )
    assert {
        key: trace.info.tags[key] for key in ("agent", "run_id", "mode", "source")
    } == {"agent": "greeter", "run_id": run_id, "mode": "normal", "source": "real"}
    assert trace.info.trace_metadata["mlflow.trace.user"] == USER
    assert trace.info.trace_metadata["mlflow.trace.session"] == events[0]["threadId"]
    assert json.loads(trace.data.request) == {
        "question": "Hi, I'm Ada",
        "mode": "normal",
    }
    assert json.loads(trace.data.response) == "Hello, Ada!"
    assert any(span.span_type == "CHAT_MODEL" for span in trace.data.spans)


def test_without_a_tracking_uri_nothing_is_traced(
    database: Engine, realm: Realm, mlflow_store: str
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        events = _run(client, realm, "Hi, I'm Ada", run_id)

    assert events[-1]["type"] == "RUN_FINISHED"
    mlflow.set_tracking_uri(mlflow_store)
    assert (
        mlflow.search_traces(
            locations=[e.experiment_id for e in mlflow.search_experiments()],
            filter_string=f"trace.client_request_id = '{run_id}'",
            return_type="list",
        )
        == []
    )
