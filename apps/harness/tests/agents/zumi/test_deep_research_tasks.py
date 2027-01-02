import json
import time
from functools import partial
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import jsonpatch
import pytest
from agent_runtime import RunRead, RunStatus
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from langchain_core.messages import AIMessage, HumanMessage, get_notification_metadata
from langgraph_sdk.client import LangGraphClient
from sqlalchemy import Engine, text
from z0_guardrail import AGENT_TRUST, Origin

from src.core.config import BrowserServer, get_settings
from src.features.tasks.service import TaskService
from tests.agents.zumi import test_zumi
from tests.agents.zumi.test_zumi import (
    TASK_TOOLS,
    HandingOverChatModel,
    McpServer,
    _ActingChatModel,
    _app,
    _call,
    _humans,
    _run,
    _system,
)
from tests.clients.test_zumi_api import ZumiApiStandIn
from tests.conftest import DAILY_LIMIT, DATABASE_URL, USER, Realm, ScriptedChatModel
from tests.features.conftest import _events, _rows, _runs, _text, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

QUESTION = "Who wrote the first program?"
REPORT = "No source I read says who wrote the first program."
SHOWN = REPORT
WRITE_PLAN = _call(
    "write_research_plan",
    sub_questions=["Who wrote the first program?", "When?"],
    note="history/first-program.md",
)
MARK_FIRST = _call(
    "write_todos",
    todos=[
        {"content": "Who wrote the first program?", "status": "completed"},
        {"content": "When?", "status": "pending"},
    ],
)
MARK_SECOND = _call(
    "write_todos",
    todos=[
        {"content": "Who wrote the first program?", "status": "completed"},
        {"content": "When?", "status": "completed"},
    ],
)
browser = test_zumi.browser
api = test_zumi.api
mcp = test_zumi.mcp


def _in_process(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> list[httpx.Response]:
    """Has deepagents call the task endpoints of the client's app in process; each
    answer, as it comes"""
    answered: list[httpx.Response] = []

    async def keep(response: httpx.Response) -> None:
        answered.append(response)

    monkeypatch.setattr(
        "deepagents.middleware.async_subagents.get_client",
        lambda url, headers: LangGraphClient(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(client.app),
                base_url=url,
                headers=headers,
                event_hooks={"response": [keep]},
            )
        ),
    )
    return answered


def _core_runs(client: TestClient) -> list[RunRead]:
    """Every run of the app's agent runtime, newest first"""
    runtime = cast(FastAPI, client.app).state.runner.runtime
    return client.portal.call(partial(runtime.runs.list, page_size=1000)).runs


def _settled(client: TestClient, runs: int) -> None:
    """Waits until exactly runs runs were created and none waits for or holds a
    worker"""
    deadline = time.monotonic() + 15
    while True:
        statuses = [run.status for run in _core_runs(client)]
        if len(statuses) == runs and not {
            RunStatus.pending,
            RunStatus.running,
        } & set(statuses):
            return
        assert time.monotonic() < deadline, statuses
        time.sleep(0.05)


def _approve(
    client: TestClient, realm: Realm, database: Engine, **props: object
) -> Response:
    """Approves the deep research plan that waits for the user, as the client does
    with forwardedProps props"""
    research = {
        row["id"]
        for row in _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
    }
    waiting = next(
        run
        for run in _core_runs(client)
        if run.thread_id in research and run.status == RunStatus.interrupted
    )
    return client.post(
        "/runs",
        headers=realm.headers(),
        json={
            "threadId": str(waiting.thread_id),
            "runId": str(uuid4()),
            "messages": [],
            "resume": [
                {
                    "interruptId": json.loads(waiting.result or b"")["outcome"][
                        "interrupts"
                    ][0]["id"],
                    "status": "resolved",
                    "payload": {"type": "approve"},
                }
            ],
            "forwardedProps": {"dailyLimit": DAILY_LIMIT, **props},
        },
    )


def _todo_statuses(events: list[dict[str, Any]]) -> list[list[str]]:
    """The statuses of the shared todos after each state event that changed them"""
    shared: dict[str, Any] = {}
    seen: list[list[str]] = []
    for event in events:
        if event["type"] == "STATE_SNAPSHOT":
            shared = event["snapshot"]
        elif event["type"] == "STATE_DELTA":
            shared = jsonpatch.apply_patch(shared, event["delta"])
        else:
            continue
        statuses = [todo["status"] for todo in shared.get("todos", [])]
        if statuses and (not seen or seen[-1] != statuses):
            seen.append(statuses)
    return seen


def test_a_deep_research_task_waits_for_its_plan_then_reports_to_zumi(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = ScriptedChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client:
        _in_process(client, monkeypatch)
        events = _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        researched = [event for _, event in _events(_approve(client, realm, database))]
        _settled(client, 5)
        runs = _runs(client, database)

    waiting, done = zumi.requests[0][-1], zumi.requests[1][-1]
    task_id = str(
        _rows(database, "SELECT id FROM threads WHERE kind = 'research'")[0]["id"]
    )
    assert _text(events) == f"Launched async subagent. task_id: {task_id}"
    assert zumi.tool_choices == ["start_async_task", None, None, None]
    assert [offered & TASK_TOOLS for offered in zumi.offered_tools] == [
        TASK_TOOLS,
        TASK_TOOLS,
        set(),
        set(),
    ]
    assert isinstance(waiting, HumanMessage)
    assert get_notification_metadata(waiting)["data"]["status"] == "waiting"
    assert isinstance(done, HumanMessage)
    assert get_notification_metadata(done) == {
        "source": "async_subagent",
        "data": {
            "task_id": task_id,
            "agent_name": "research-agent",
            "status": "success",
            "run_id": done.additional_kwargs["lc_data"]["run_id"],
        },
    }
    assert done.text.startswith("An async subagent task you started has an update.")
    assert (
        AGENT_TRUST.wrap_untrusted("result", SHOWN, Origin.AI)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        in done.text
    )
    assert _humans(research, 0) == [QUESTION]
    assert "The user asked for deep research" in _system(research, 0)
    assert [
        e["toolCallName"] for e in researched if e["type"] == "TOOL_CALL_START"
    ] == ["write_research_plan", "write_todos", "write_todos"]
    assert _todo_statuses(researched) == [
        ["pending", "pending"],
        ["completed", "pending"],
        ["completed", "completed"],
    ]
    assert _text(researched) == SHOWN
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def test_a_wake_without_news_of_its_task_ends_without_zumis_model(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Again.")]
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _in_process(client, monkeypatch)
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        with database.begin() as connection:
            connection.execute(
                text(
                    "WITH wake AS (INSERT INTO outbox (subject, message)"
                    " SELECT 'threads.wake', jsonb_build_object('runId', runs.id,"
                    " 'threadId', runs.thread_id) FROM runs"
                    " WHERE client_id = 'zumi-channel'"
                    " RETURNING message->>'runId' AS run_id) SELECT pg_notify("
                    "current_schema() || '.run_wakes', run_id) FROM wake"
                )
            )
        _settled(client, 4)
        runs = _runs(client, database)
        app = cast(FastAPI, client.app)
        saved = client.portal.call(
            app.state.checkpointer.aget_tuple,
            {
                "configurable": {
                    "thread_id": _thread(client, realm),
                    "checkpoint_ns": "",
                }
            },
        )
        task_id = _rows(database, "SELECT id FROM threads WHERE kind = 'research'")[0][
            "id"
        ]
        news = client.portal.call(
            TaskService(
                app.state.sessions,
                app.state.runner,
                get_settings().deep_research.max_report_chars,
            ).news,
            UUID(USER),
            task_id,
            uuid4(),
            saved.checkpoint["channel_values"],
        )

    assert len(zumi.requests) == 1
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]
    assert news is None


def test_a_zumi_run_outliving_its_first_run_token_still_calls_its_tasks(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    api.expires_in = 2
    monkeypatch.setenv("ZUMI_HARNESS_MCP__RENEW_BEFORE_S", "1")
    monkeypatch.setenv("ZUMI_HARNESS_AUTH__LEEWAY_S", "0")
    zumi = _ActingChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            _call("list_async_tasks"),
            AIMessage("Your research has started."),
        ],
        act=lambda: time.sleep(2.5) if len(zumi.requests) == 1 else None,
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        answered = _in_process(client, monkeypatch)
        events = _run(client, realm, QUESTION)
        _settled(client, 3)

    signed = [
        response for response in answered if "authorization" in response.request.headers
    ]
    assert _text(events) == "Your research has started."
    assert [response.status_code for response in signed if response.is_error] == []
    assert len({response.request.headers["authorization"] for response in signed}) > 1
    assert zumi.requests[2][-1].text.startswith("1 tracked task(s):")
