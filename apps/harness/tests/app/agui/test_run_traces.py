import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar, override
from uuid import uuid4

import mlflow
import pytest
from dependency_injector import providers
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from mlflow.entities import Feedback
from mlflow.genai import review_queues
from sqlalchemy import Engine

from src.agents import Agent, build_agent
from src.app.agui import Executable
from src.app.app import create_app
from src.app.container import Container
from src.core.config import get_settings
from src.features.threads.enums import ThreadKind
from src.infrastructure import log_check
from tests.conftest import DAILY_LIMIT, DATABASE_URL, USER, Realm, ScriptedChatModel
from tests.features.conftest import GPT, GREETER, _app, _body, _events, _run, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


class _FakeMlflow(BaseHTTPRequestHandler):
    """An MLflow that finds the experiment while finds_experiment is set and answers
    503 to the rest, as one that is down does, recording each request's path"""

    finds_experiment = True
    paths: ClassVar[list[str]] = []

    def _answer(self) -> None:
        self.paths.append(self.path)
        if self.finds_experiment and "/experiments/get-by-name" in self.path:
            body = json.dumps(
                {
                    "experiment": {
                        "experiment_id": "1",
                        "name": "zumi",
                        "artifact_location": "mlflow-artifacts:/1",
                        "lifecycle_stage": "active",
                    }
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = b""
            self.send_response(503)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PATCH = do_DELETE = _answer

    @override
    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def fake_mlflow(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_FakeMlflow]]:
    """Traces the app's runs to a _FakeMlflow that finds the experiment"""
    _FakeMlflow.finds_experiment = True
    _FakeMlflow.paths = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMlflow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"http://127.0.0.1:{server.server_port}")
    get_settings.cache_clear()
    yield _FakeMlflow
    server.shutdown()
    server.server_close()


@tool
async def fail_a_check() -> str:
    """Fails one of the run's checks"""
    log_check("code_checks", False, "A claim cites no source", None)
    return "Checked"


def _checking_app(model: ScriptedChatModel) -> FastAPI:
    """The greeter app with a tool that fails one of the run's checks"""
    container = Container()
    container.executables.override(
        providers.List(
            providers.Object(
                Executable(
                    name="greeter",
                    model_provider="openai",
                    thread_kinds=frozenset(ThreadKind),
                    open_graph=lambda *_: nullcontext(
                        build_agent(
                            Agent.load(GREETER, GPT),
                            model=model,
                            recursion_limit=15,
                            tools=(fail_a_check,),
                        ).copy(update={"checkpointer": container.checkpointer()})
                    ),
                )
            )
        )
    )
    return create_app(container)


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


def test_only_the_eval_commands_client_may_mark_a_run_as_an_eval(
    database: Engine,
    realm: Realm,
    mlflow_experiment: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EVALS_KEYCLOAK_CLIENT_ID", "zumi-evals")
    get_settings.cache_clear()
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        thread = _thread(client, realm)
        refused = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                **_body(thread, str(uuid4())),
                "forwardedProps": {"dailyLimit": DAILY_LIMIT, "source": "eval"},
            },
        )
        events = _events(
            client.post(
                "/runs",
                headers=realm.headers(azp="zumi-evals"),
                json={
                    **_body(thread, run_id),
                    "forwardedProps": {"dailyLimit": DAILY_LIMIT, "source": "eval"},
                },
            )
        )

    assert refused.status_code == 403
    assert events[-1][1]["type"] == "RUN_FINISHED"
    assert _trace(run_id).info.tags["source"] == "eval"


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
            f"/runs/{run_id}/feedback",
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


def test_a_users_latest_rating_of_an_answer_replaces_their_earlier_one(
    database: Engine, realm: Realm, mlflow_experiment: str
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        for rating, comment in [("down", "Wrong name."), ("up", "My mistake.")]:
            response = client.post(
                f"/runs/{run_id}/feedback",
                headers=realm.headers(),
                json={"rating": rating, "comment": comment},
            )
            assert response.status_code == 204

    ratings = _ratings(_trace(run_id).info.trace_id)
    assert [
        (feedback.value, feedback.rationale) for feedback in ratings if feedback.valid
    ] == [(True, "My mistake.")]


def test_only_the_runs_own_user_may_rate_it(
    database: Engine, realm: Realm, mlflow_experiment: str
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        response = client.post(
            f"/runs/{run_id}/feedback",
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
            f"/runs/{run_id}/feedback",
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
            f"/runs/{run_id}/feedback",
            headers=realm.headers(),
            json={"rating": "up"},
        )

    assert response.status_code == 503


def test_a_run_that_failed_a_check_ends_and_the_app_stops_promptly_while_mlflow_is_down(
    database: Engine,
    realm: Realm,
    fake_mlflow: type[_FakeMlflow],
    traced_at_once: None,
):
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[{"name": "fail_a_check", "args": {}, "id": "check"}],
            ),
            AIMessage("Hello, Ada!"),
        ]
    )
    started = time.monotonic()

    with TestClient(_checking_app(model)) as client:
        events = _run(client, realm, "Hi, I'm Ada")
        ended = time.monotonic()

    assert events[-1]["type"] == "RUN_FINISHED"
    assert ended - started < 10
    assert time.monotonic() - ended < 10


def test_the_app_starts_and_runs_promptly_while_mlflow_does_not_answer(
    database: Engine, realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with socket.create_server(("127.0.0.1", 0)) as silent:
        monkeypatch.setenv(
            "MLFLOW_TRACKING_URI", f"http://127.0.0.1:{silent.getsockname()[1]}"
        )
        get_settings.cache_clear()
        started = time.monotonic()
        with TestClient(_app(model)) as client:
            events = _run(client, realm, "Hi, I'm Ada")
            ran = time.monotonic() - started

    assert events[-1]["type"] == "RUN_FINISHED"
    assert ran < 3


def test_runs_are_traced_once_mlflow_answers(
    database: Engine,
    realm: Realm,
    fake_mlflow: type[_FakeMlflow],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__RECONNECT_S", "0.1")
    fake_mlflow.finds_experiment = False
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    def traced() -> bool:
        mlflow.flush_trace_async_logging()
        return any("/mlflow/traces" in path for path in fake_mlflow.paths)

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada")
        traced_while_down = traced()
        fake_mlflow.finds_experiment = True
        deadline = time.monotonic() + 10
        while not traced() and time.monotonic() < deadline:
            _run(client, realm, "Hi, I'm Ada")

    assert traced_while_down is False
    assert traced()


def test_a_rating_while_mlflow_is_down_is_refused_promptly(
    database: Engine,
    realm: Realm,
    fake_mlflow: type[_FakeMlflow],
    traced_at_once: None,
):
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with TestClient(_app(model)) as client:
        _run(client, realm, "Hi, I'm Ada", run_id)
        started = time.monotonic()
        response = client.post(
            f"/runs/{run_id}/feedback",
            headers=realm.headers(),
            json={"rating": "down"},
        )
        took = time.monotonic() - started

    assert response.status_code == 503
    assert took < 10
