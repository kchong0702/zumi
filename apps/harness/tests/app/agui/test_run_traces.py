import json
from uuid import uuid4

import mlflow
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from mlflow.entities import Feedback
from mlflow.genai import review_queues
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


def _reviewed() -> set[str]:
    try:
        queue = review_queues.get_review_queue(name="failures")
    except mlflow.exceptions.MlflowException:
        return set()
    return {
        item.item_id for item in review_queues.list_review_queue_items(queue.queue_id)
    }


def _ratings(trace_id: str) -> list[Feedback]:
    return [
        assessment
        for assessment in mlflow.get_trace(trace_id).info.assessments
        if isinstance(assessment, Feedback) and assessment.name == "user_rating"
    ]


@pytest.mark.parametrize(("rating", "helpful"), [("up", True), ("down", False)])
def test_a_users_rating_of_an_answer_is_feedback_on_its_trace_and_a_down_is_reviewed(
    database: Engine, realm: Realm, mlflow_experiment: str, rating: str, helpful: bool
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        response = client.post(
            f"/greeter/runs/{run_id}/feedback",
            headers=realm.headers(),
            json={"rating": rating, "comment": "It got my name right."},
        )

    assert response.status_code == 204
    trace_id = _trace(run_id).info.trace_id
    [feedback] = _ratings(trace_id)
    assert feedback.value is helpful
    assert feedback.rationale == "It got my name right."
    assert (feedback.source.source_type, feedback.source.source_id) == ("HUMAN", USER)
    assert (trace_id in _reviewed()) is not helpful


def test_only_the_runs_own_user_may_rate_it(
    database: Engine, realm: Realm, mlflow_experiment: str
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        response = client.post(
            f"/greeter/runs/{run_id}/feedback",
            headers=realm.headers(sub=str(uuid4())),
            json={"rating": "down"},
        )

    assert response.status_code == 404
    assert _ratings(_trace(run_id).info.trace_id) == []


def test_a_comment_over_the_limit_is_refused(
    database: Engine, realm: Realm, mlflow_experiment: str, monkeypatch
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__MAX_COMMENT_CHARS", "5")
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        response = client.post(
            f"/greeter/runs/{run_id}/feedback",
            headers=realm.headers(),
            json={"rating": "down", "comment": "Too long"},
        )

    assert response.status_code == 422
    assert _ratings(_trace(run_id).info.trace_id) == []


def test_a_rating_while_runs_are_not_traced_is_refused(database: Engine, realm: Realm):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        response = client.post(
            f"/greeter/runs/{run_id}/feedback",
            headers=realm.headers(),
            json={"rating": "up"},
        )

    assert response.status_code == 503
