import asyncio
import json
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, cast, override
from uuid import uuid4

import jsonschema
import nats
import pytest
from agent_runtime import RunRead, RunStatus
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from langchain.tools import ToolRuntime
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    get_notification_metadata,
)
from langchain_core.outputs import ChatResult
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.deep_research import discarded
from src.agents.zumi import async_tasks, research_mode_middleware
from src.agents.zumi.async_tasks import AsyncTasksMiddleware
from src.agents.zumi.research_mode_middleware import deep_research_started
from src.core.config import BrowserServer, NatsSettings, get_settings
from src.core.runners.runner import Runner
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import get_or_create_thread
from src.shared.outbox.enums import Subject
from tests.agents.zumi import test_zumi
from tests.agents.zumi.test_zumi import (
    HandingOverChatModel,
    McpServer,
    _app,
    _call,
    _humans,
    _run,
    _system,
    _until,
)
from tests.clients.test_zumi_api import ZumiApiStandIn
from tests.conftest import (
    DATABASE_URL,
    NATS_URL,
    USER,
    Realm,
    ScriptedChatModel,
    crash,
)
from tests.features.conftest import Event, _events, _rows, _runs, _text, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

QUESTION = "Who wrote the first program?"
REPORT = "No source I read says who wrote the first program."
SHOWN = (
    "Couldn't verify: ` Sub-question 1: Who wrote the first program? `, "
    f"` Sub-question 2: When? `\n\n{REPORT}"
)
WRITE_PLAN = _call(
    "write_research_plan",
    sub_questions=["Who wrote the first program?", "When?"],
    note="history/first-program.md",
)
MARK_FIRST = _call("mark_sub_question", number=1, status="not_found")
MARK_SECOND = _call("mark_sub_question", number=2, status="not_found")
browser = test_zumi.browser
api = test_zumi.api
mcp = test_zumi.mcp
RESEARCH_MAY_ANSWER = threading.Event()
"""Lets the research agent's held model answer"""
RESEARCH_STALLED = threading.Event()
"""Set once the stalling research model is stalled"""
RESEARCH_MAY_GO_ON = threading.Event()
"""Lets the stalling research model go on"""
ZUMI_CALLED = threading.Event()
"""Set once Zumi's held model is called"""
ZUMI_MAY_ANSWER = threading.Event()
"""Lets Zumi's held model answer"""


@pytest.fixture(autouse=True)
def held() -> Iterator[None]:
    """A research agent that answers only once a test lets it, and at the test's
    end"""
    RESEARCH_MAY_ANSWER.clear()
    RESEARCH_STALLED.clear()
    RESEARCH_MAY_GO_ON.clear()
    ZUMI_CALLED.clear()
    ZUMI_MAY_ANSWER.clear()
    yield
    RESEARCH_MAY_ANSWER.set()
    RESEARCH_MAY_GO_ON.set()
    ZUMI_MAY_ANSWER.set()


class _HeldChatModel(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        assert RESEARCH_MAY_ANSWER.wait(10)
        return super()._generate(*args, **kwargs)


class _HeldZumiModel(HandingOverChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        if kwargs.get("tool_choice") is None:
            ZUMI_CALLED.set()
            assert ZUMI_MAY_ANSWER.wait(10)
        return super()._generate(*args, **kwargs)


class _StallingZumiModel(HandingOverChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        """Stalls on the first call it isn't made to hand over until the test lets it
        go on, and answers the next at once"""
        if kwargs.get("tool_choice") is None and not ZUMI_CALLED.is_set():
            ZUMI_CALLED.set()
            assert ZUMI_MAY_ANSWER.wait(10)
        return super()._generate(*args, **kwargs)


class _FollowUpHeldModel(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        """Answers the first four calls at once, and stalls on the fifth until the test
        lets it go on"""
        if len(self.requests) == 4:
            RESEARCH_STALLED.set()
            assert RESEARCH_MAY_GO_ON.wait(10)
        return super()._generate(*args, **kwargs)


class _StallingChatModel(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        """Answers the first call once a test lets it, and stalls on the next until the
        test ends"""
        assert RESEARCH_MAY_ANSWER.wait(10)
        if self.requests:
            RESEARCH_STALLED.set()
            assert RESEARCH_MAY_GO_ON.wait(30)
        return super()._generate(*args, **kwargs)


class _TaskChatModel(HandingOverChatModel):
    @override
    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        """Replies as scripted, with the task_id the last task tool named in place of
        each tool call argument written TASK"""
        result = super()._generate(messages, *args, **kwargs)
        reply = result.generations[0].message
        assert isinstance(reply, AIMessage)
        found = [
            match[1]
            for message in messages
            for match in re.finditer(
                r"(?:task_id: |<task-id>)([0-9a-f-]{36})", message.text
            )
        ]
        reply.tool_calls = [
            {
                **call,
                "args": {
                    key: found[-1] if value == "TASK" else value
                    for key, value in call["args"].items()
                },
            }
            for call in reply.tool_calls
        ]
        return result


class _DroppingZumiModel(HandingOverChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        """Fails the first call it isn't made to hand over, as a dropped database
        connection does, and answers as scripted after"""
        if kwargs.get("tool_choice") is None and not ZUMI_CALLED.is_set():
            ZUMI_CALLED.set()
            raise OperationalError("SELECT", {}, ConnectionError("dropped"))
        return super()._generate(*args, **kwargs)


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


def _waiting(client: TestClient) -> None:
    """Waits until a run waits for the user"""
    deadline = time.monotonic() + 15
    while RunStatus.interrupted not in {run.status for run in _core_runs(client)}:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _wake_runs(database: Engine, runs: int) -> None:
    """Waits until at least runs wake runs were recorded"""
    deadline = time.monotonic() + 15
    while (
        len(_rows(database, "SELECT id FROM runs WHERE client_id = 'harness-wake'"))
        < runs
    ):
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _publish_wake(database: Engine, attempts: int = 0) -> None:
    """Wakes Zumi's thread for a run no wake is kept for, as another task run's end
    would, with attempts already used"""
    with database.begin() as connection:
        connection.execute(
            text(
                "WITH wake AS (INSERT INTO outbox (subject, message, attempts)"
                " SELECT 'threads.wake', jsonb_build_object("
                "'runId', runs.id, 'threadId', task.parent_thread_id), :attempts"
                " FROM runs, threads AS task"
                " WHERE task.kind = 'research' AND task.parent_thread_id IS NOT NULL"
                " AND runs.id::text NOT IN (SELECT message->>'runId' FROM outbox"
                " WHERE subject = 'threads.wake') LIMIT 1"
                " RETURNING message->>'runId' AS run_id) SELECT pg_notify("
                "current_schema() || '.run_wakes', run_id) FROM wake"
            ),
            {"attempts": attempts},
        )


def _steps(*statuses: str) -> list[dict[str, str]]:
    """The listed steps of WRITE_PLAN's plan with statuses"""
    return [
        {"question": question, "status": status}
        for question, status in zip(
            ["Who wrote the first program?", "When?"], statuses, strict=True
        )
    ]


def _answer(
    client: TestClient,
    realm: Realm,
    database: Engine,
    decision: dict[str, object],
    interrupt_id: str | None = None,
) -> Response:
    """Answers the deep research plan that last waited for the user, or the one
    interrupt_id names, with decision, as the client does"""
    research = {
        row["id"]
        for row in _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
    }
    waiting = next(
        run
        for run in _core_runs(client)
        if run.thread_id in research
        and run.status == RunStatus.interrupted
        and run.result is not None
        and json.loads(run.result)["type"] == "RUN_FINISHED"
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
                    "interruptId": interrupt_id
                    or json.loads(waiting.result or b"")["outcome"]["interrupts"][0][
                        "id"
                    ],
                    "status": "resolved",
                    "payload": decision,
                }
            ],
        },
    )


def _decide(
    client: TestClient,
    realm: Realm,
    database: Engine,
    decision: dict[str, object],
) -> list[Event]:
    """Answers the deep research plan waiting for the user with decision, streaming
    the run that goes on"""
    return [event for _, event in _events(_answer(client, realm, database, decision))]


def test_a_deep_research_task_waits_for_its_plan_then_reports_to_zumi(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _HeldChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        waiting_list = client.get("/deep-research", headers=realm.headers())
        strangers_list = client.get(
            "/deep-research", headers=realm.headers(sub=str(uuid4()))
        )
        [paused] = [
            run for run in _core_runs(client) if run.status == RunStatus.interrupted
        ]
        researched = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)
        ended_list = client.get("/deep-research", headers=realm.headers())
        thread = _thread(client, realm)
        transcript = client.get(
            f"/threads/{thread}/messages", headers=realm.headers()
        ).json()
        runs = _runs(client, database)

    waiting, done = zumi.requests[0][-1], zumi.requests[1][-1]
    task_id = str(
        _rows(database, "SELECT id FROM threads WHERE kind = 'research'")[0]["id"]
    )
    assert _text(events) == deep_research_started()
    assert zumi.tool_choices == ["start_async_task", None, None]
    assert [
        (e["type"], e.get("toolCallName") or e.get("content"))
        for e in events
        if e["type"].startswith("TOOL_CALL")
    ] == [
        ("TOOL_CALL_START", "start_async_task"),
        ("TOOL_CALL_END", None),
        ("TOOL_CALL_RESULT", f"Started the task. task_id: {task_id}"),
    ]
    assert isinstance(done, HumanMessage)
    assert get_notification_metadata(waiting)["data"]["status"] == "waiting"
    assert get_notification_metadata(done) == {
        "source": "async_subagent",
        "data": {
            "task_id": task_id,
            "agent_name": "research-agent",
            "status": "success",
            "run_id": done.additional_kwargs["lc_data"]["run_id"],
        },
    }
    assert REPORT in done.text
    assert "sothoth" not in (waiting.text + done.text).lower()
    assert _humans(research, 0) == [QUESTION]
    assert "The user asked for deep research" in _system(research, 0)
    assert [
        (e["round"], [step["status"] for step in e["steps"]])
        for e in (
            event["value"]
            for event in researched
            if event["type"] == "CUSTOM" and event["name"] == "deep_research_progress"
        )
    ] == [(1, ["open", "open"]), (1, ["not_found", "open"]), (1, ["not_found"] * 2)]
    assert _text(researched) == SHOWN
    [listed] = waiting_list.json()
    assert listed["elapsedS"] > 0
    assert {**listed, "elapsedS": 0} == {
        "threadId": task_id,
        "runId": str(paused.run_id),
        "status": "awaiting_approval",
        "question": QUESTION,
        "elapsedS": 0,
        "steps": _steps("open", "open"),
        "round": 0,
        "maxRounds": 3,
        "note": "history/first-program.md",
        "interruptId": json.loads(paused.result or b"")["outcome"]["interrupts"][0][
            "id"
        ],
    }
    assert strangers_list.json() == []
    assert ended_list.json() == []
    assert [(m["role"], m["content"]) for m in transcript] == [
        ("user", QUESTION),
        ("assistant", deep_research_started()),
        ("assistant", "Your plan is ready."),
        ("assistant", "Your report is done."),
    ]
    assert _rows(
        database,
        "SELECT kind, parent_thread_id = :zumi AS started_by_zumi"
        " FROM threads ORDER BY created_at",
        zumi=thread,
    ) == [
        {"kind": "general", "started_by_zumi": None},
        {"kind": "research", "started_by_zumi": True},
    ]
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def _listed_in_round(
    client: TestClient, realm: Realm, round_: int
) -> list[dict[str, Any]]:
    """The caller's deep research listing once its first entry reached round_, which
    the run's events may record after the model is called"""
    deadline = time.monotonic() + 10
    while True:
        listed = client.get("/deep-research", headers=realm.headers()).json()
        if listed and listed[0]["round"] == round_:
            return listed
        assert time.monotonic() < deadline, listed
        time.sleep(0.05)


def test_a_deep_research_run_whose_replica_died_still_reports_to_zumi(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    dying = _app(
        HandingOverChatModel(replies=[AIMessage("Your plan is ready.")]),
        _StallingChatModel(replies=[WRITE_PLAN, MARK_FIRST]),
        browser,
    )
    zumi = HandingOverChatModel(replies=[AIMessage("Your report is done.")])
    research = ScriptedChatModel(replies=[MARK_FIRST, MARK_SECOND, AIMessage(REPORT)])
    pool = ThreadPoolExecutor()

    dying.__enter__()
    _run(dying, realm, QUESTION, mode="deep_research")
    RESEARCH_MAY_ANSWER.set()
    _settled(dying, 3)
    pool.submit(_decide, dying, realm, database, {"type": "approve"})
    assert RESEARCH_STALLED.wait(10)
    running = _listed_in_round(dying, realm, 1)
    crash(dying, monkeypatch)
    RESEARCH_MAY_GO_ON.set()
    pool.shutdown(wait=False, cancel_futures=True)
    with _app(zumi, research, browser) as client:
        _settled(client, 5)
        runs = _runs(client, database)

    done = zumi.requests[0][-1]
    assert [
        (e["status"], e["round"], e["steps"], e["interruptId"]) for e in running
    ] == [("running", 1, _steps("open", "open"), None)]
    assert get_notification_metadata(done)["data"]["status"] == "success"
    assert REPORT in done.text
    assert _rows(
        database,
        "SELECT messages.content FROM messages JOIN threads"
        " ON threads.id = messages.thread_id WHERE threads.kind = 'research'"
        " AND messages.role = 'assistant'",
    ) == [{"content": SHOWN}]
    assert [run["status"] for run in runs] == [
        "success",
        "interrupted",
        "success",
        "success",
        "success",
    ]


def test_a_decision_that_doesnt_fit_the_plan_keeps_it_waiting(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _HeldChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )
    empty_plan = {
        "type": "edit",
        "edited_action": {
            "name": "write_research_plan",
            "args": {"sub_questions": [], "note": "history/first-program.md"},
        },
    }

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        refused = _decide(client, realm, database, empty_plan)
        _settled(client, 4)
        listed = client.get("/deep-research", headers=realm.headers()).json()
        _decide(client, realm, database, {"type": "approve"})
        _settled(client, 6)
        runs = _runs(client, database)

    assert refused[-1]["type"] == "RUN_ERROR"
    assert refused[-1]["code"] == "invalid_resume"
    assert [(entry["status"], entry["steps"]) for entry in listed] == [
        ("awaiting_approval", _steps("open", "open"))
    ]
    assert listed[0]["interruptId"] is not None
    assert REPORT in zumi.requests[-1][-1].text
    assert [
        get_notification_metadata(request[-1])["data"]["status"]
        for request in zumi.requests
    ] == ["waiting", "success"]
    assert [run["status"] for run in runs] == [
        "success",
        "interrupted",
        "success",
        "interrupted",
        "success",
        "success",
    ]


def test_a_change_the_user_asks_for_is_planned_again_and_waits_for_them(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[
            AIMessage("Your plan is ready."),
            AIMessage("Your new plan is ready."),
            AIMessage("Your report is done."),
        ]
    )
    research = _HeldChatModel(
        replies=[
            WRITE_PLAN,
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "write_research_plan",
                        "args": {
                            "sub_questions": ["Where was the first program written?"],
                            "note": "history/first-program.md",
                        },
                        "id": "c-changed-plan",
                    }
                ],
            ),
            MARK_FIRST,
            AIMessage(REPORT),
        ]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        [first] = client.get("/deep-research", headers=realm.headers()).json()
        changed = _decide(
            client, realm, database, {"type": "respond", "message": "Only ask where"}
        )
        _settled(client, 5)
        outdated = _answer(
            client, realm, database, {"type": "approve"}, first["interruptId"]
        )
        listed = client.get("/deep-research", headers=realm.headers()).json()
        researched = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 8)
        late = _answer(client, realm, database, {"type": "approve"})
        ended_list = client.get("/deep-research", headers=realm.headers())

    assert changed[-1]["outcome"]["type"] == "interrupt"
    assert [event for _, event in _events(outdated)][-1]["code"] == "invalid_resume"
    assert late.status_code == 409
    assert [e["interruptId"] for e in listed] == [
        changed[-1]["outcome"]["interrupts"][0]["id"]
    ]
    assert ended_list.json() == []
    assert research.requests[1][-1].text == "Only ask where"
    assert [(e["status"], e["round"], e["steps"]) for e in listed] == [
        (
            "awaiting_approval",
            0,
            [{"question": "Where was the first program written?", "status": "open"}],
        )
    ]
    assert _text(researched).endswith(REPORT)
    assert [
        get_notification_metadata(request[-1])["data"]["status"]
        for request in zumi.requests
    ] == ["waiting", "waiting", "success"]


def test_a_task_and_its_wake_stay_in_the_trace_of_the_users_message(
    database: Engine, realm: Realm, browser: BrowserServer
):
    trace = uuid4().hex
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        client.headers["traceparent"] = f"00-{trace}-00f067aa0ba902b7-01"
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        traces = [(run.graph_id, run.traceparent) for run in _core_runs(client)]

    assert [(graph, (sent or "").split("-")[1]) for graph, sent in traces] == [
        ("zumi", trace),
        ("sothoth", trace),
        ("zumi", trace),
    ][::-1]


def test_a_second_wake_for_the_same_news_tells_zumi_nothing(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Again.")]
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        _publish_wake(database)
        _settled(client, 4)
        runs = _runs(client, database)

    assert len(zumi.requests) == 1
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


@pytest.mark.nats
def test_a_wake_runs_start_is_published_on_runs_started(
    database: Engine, realm: Realm, browser: BrowserServer, nats_streams: NatsSettings
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        deadline = time.monotonic() + 15
        while outbox := _rows(database, "SELECT subject FROM outbox"):
            assert time.monotonic() < deadline, outbox
            time.sleep(0.05)

    async def started() -> list[object]:
        connection = await nats.connect(NATS_URL)
        jetstream = connection.jetstream()
        info = await jetstream.stream_info(nats_streams.runs_started_stream)
        found = [
            json.loads(
                (await jetstream.get_msg(nats_streams.runs_started_stream, seq)).data
                or b""
            )
            for seq in range(info.state.first_seq, info.state.last_seq + 1)
        ]
        await connection.close()
        return found

    [wake] = _rows(database, "SELECT id FROM runs WHERE client_id = 'harness-wake'")
    published = asyncio.run(started())
    assert published == [{"runId": wake["id"], "userId": USER}]
    jsonschema.validate(
        published[0],
        json.loads(
            (
                Path(__file__).resolve().parents[5]
                / "lib"
                / "nats"
                / f"{Subject.runs_started}.schema.json"
            ).read_text()
        ),
    )


def test_a_task_and_its_wake_on_a_full_harness_wait_for_a_free_worker(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__MAX_WORKERS", "1")
    get_settings.cache_clear()

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        runs = _runs(client, database)

    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def test_the_users_message_takes_zumis_thread_from_a_wake_and_hears_its_news(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _StallingZumiModel(
        replies=[AIMessage("Hi, and your plan is ready."), AIMessage("Late.")]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        assert ZUMI_CALLED.wait(10)
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Hello"}],
            },
        )
        ZUMI_MAY_ANSWER.set()
        _settled(client, 4)
        runs = _runs(client, database)

    assert response.status_code == 200
    assert _text([event for _, event in _events(response)]) == (
        "Hi, and your plan is ready."
    )
    told, asked = [m for m in zumi.requests[0] if m.type == "human"][-2:]
    assert get_notification_metadata(told)["data"]["status"] == "waiting"
    assert asked.text == "Hello"
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "zumi-channel", "status": "success"},
    ]


def test_runs_the_harness_starts_neither_ask_the_zumi_api_for_a_run_token_nor_end_there(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        asked = str(_run(client, realm, QUESTION, mode="deep_research")[0]["runId"])
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        _until(lambda: bool(api.ended))

    assert set(api.asked) == {asked}
    assert [run_id for run_id, _ in api.registered] == [asked]
    assert api.ended == {asked}


def test_a_discarded_plan_reaches_zumi_as_a_cancelled_task(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[
            AIMessage("Your plan is ready."),
            _call("list_async_tasks"),
            AIMessage("You discarded it."),
        ]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        events = _decide(client, realm, database, {"type": "reject"})
        _settled(client, 5)
        runs = _runs(client, database)

    told = zumi.requests[1][-1]
    assert get_notification_metadata(told)["data"]["status"] == "cancelled"
    assert [m.text for m in zumi.requests[2] if m.type == "tool"][-1].endswith(
        "status: cancelled"
    )
    assert "deep_research_discarded" in [
        e["name"] for e in events if e["type"] == "CUSTOM"
    ]
    assert events[-1]["outcome"] == {"type": "cancelled"}
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]
    assert _rows(
        database,
        "SELECT role FROM messages JOIN threads ON threads.id = messages.thread_id"
        " WHERE threads.kind = 'research'",
    ) == [{"role": "user"}]


def test_research_whose_plans_keep_failing_reaches_zumi_as_an_error(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_DEEP_RESEARCH__MAX_PLAN_REFUSALS", "0")
    get_settings.cache_clear()
    zumi = HandingOverChatModel(replies=[AIMessage("The research found no plan.")])
    research = ScriptedChatModel(
        replies=[
            _call(
                "write_research_plan",
                sub_questions=["Who wrote the first program?"],
                note="sources/first-program.md",
            )
        ]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        runs = _runs(client, database)
        codes = [run.error_code for run in _core_runs(client)]

    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "error"
    )
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "error"},
        {"client_id": "harness-wake", "status": "success"},
    ]
    assert codes == [None, "plan_refused", None]


def test_a_report_that_reads_like_a_discarded_plan_reaches_zumi_as_a_success(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _HeldChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(discarded())]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)

    told = zumi.requests[1][-1]
    assert get_notification_metadata(told)["data"]["status"] == "success"


def test_zumi_is_told_a_long_report_only_up_to_max_report_chars(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_DEEP_RESEARCH__MAX_REPORT_CHARS", "20")
    get_settings.cache_clear()
    zumi = _TaskChatModel(
        replies=[
            AIMessage("Your plan is ready."),
            _call("check_async_task", task_id="TASK"),
            AIMessage("Your report is done."),
        ]
    )
    research = ScriptedChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)

    told = zumi.requests[1][-1].text
    checked = [m.text for m in zumi.requests[2] if m.type == "tool"][-1]
    for shown in (told, checked):
        assert SHOWN[:20] in shown
        assert SHOWN[:21] not in shown
        assert "longer than 20 characters" in shown


def test_the_listing_shows_a_follow_ups_question_and_time_not_the_first_ones(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _TaskChatModel(
        replies=[
            AIMessage("Your plan is ready."),
            AIMessage("Your report is done."),
            _call("update_async_task", task_id="TASK", message="In which year?"),
            AIMessage("Sent."),
        ]
    )
    research = _FollowUpHeldModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT), WRITE_PLAN]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)
        _run(client, realm, "Ask it in which year")
        assert RESEARCH_STALLED.wait(10)
        deadline = time.monotonic() + 10
        while (
            listed := client.get("/deep-research", headers=realm.headers()).json()[0]
        )["steps"] is not None:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        [since] = _rows(
            database,
            "SELECT extract(epoch FROM now() - max(runs.created_at)) AS s FROM runs"
            " JOIN threads ON threads.id = runs.thread_id"
            " WHERE threads.kind = 'research'",
        )
        RESEARCH_MAY_GO_ON.set()
        _settled(client, 8)

    assert (listed["status"], listed["question"]) == ("running", "In which year?")
    assert (listed["steps"], listed["round"], listed["note"]) == (None, None, None)
    assert listed["elapsedS"] <= since["s"]


def test_zumi_starts_and_lists_a_task_with_deepagents_tools(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _TaskChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            AIMessage("I've started it."),
            _call("list_async_tasks"),
            _call("update_async_task", task_id="TASK", message="In which year?"),
            AIMessage("It waits for you."),
        ]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, QUESTION)
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)

    tools = [m.text for m in zumi.requests[-1] if m.type == "tool"]
    assert _text(events) == "I've started it."
    assert tools[0].startswith("Started the task. task_id: ")
    assert re.fullmatch(
        r"- task_id: [0-9a-f-]{36}  agent: research-agent  status: waiting", tools[1]
    )
    assert tools[2] == "The task is waiting, so it takes no follow-up yet."
    assert len(research.requests) == 1


def test_zumi_cancels_a_running_task(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _TaskChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            AIMessage("I've started it."),
            _call("cancel_async_task", task_id="TASK"),
            AIMessage("Cancelled."),
        ]
    )
    research = _HeldChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION)
        _run(client, realm, "Cancel it")
        _settled(client, 4)
        RESEARCH_MAY_ANSWER.set()
        runs = _runs(client, database)

    assert len(zumi.requests) == 4
    assert [m.text for m in zumi.requests[3] if m.type == "tool"][-1] == (
        "Cancelled the task."
    )
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def test_zumi_cancelling_a_task_cancels_the_messages_queued_on_its_thread(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _TaskChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            AIMessage("I've started it."),
            _call("cancel_async_task", task_id="TASK"),
            AIMessage("Cancelled."),
        ]
    )
    research = _HeldChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])
    queued_id = str(uuid4())

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION)
        [task] = _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
        queued = pool.submit(
            client.post,
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": str(task["id"]),
                "runId": queued_id,
                "messages": [{"id": "m", "role": "user", "content": "And when?"}],
            },
        )
        deadline = time.monotonic() + 5
        while [
            run.status for run in _core_runs(client) if str(run.run_id) == queued_id
        ] != [RunStatus.queued]:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        _run(client, realm, "Cancel it")
        _settled(client, 5)
        RESEARCH_MAY_ANSWER.set()
        [*_, finished] = [event for _, event in _events(queued.result(10))]
        runs = _runs(client, database)

    assert [m.text for m in zumi.requests[3] if m.type == "tool"][-1] == (
        "Cancelled the task."
    )
    assert finished["outcome"] == {"type": "cancelled"}
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def test_a_task_on_a_full_harness_is_pending_until_it_starts_and_cancels_at_once(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = _TaskChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            _call("check_async_task", task_id="TASK"),
            _call("list_async_tasks", status_filter="pending"),
            _call("cancel_async_task", task_id="TASK"),
            AIMessage("Cancelled."),
        ]
    )
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__MAX_WORKERS", "1")
    get_settings.cache_clear()

    with _app(zumi, ScriptedChatModel(replies=[]), browser) as client:
        _run(client, realm, QUESTION)
        _settled(client, 2)
        runs = _runs(client, database)

    [task] = _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
    assert [m.text for m in zumi.requests[-1] if m.type == "tool"] == [
        (
            "Queued the task, which starts when the harness has a free worker."
            f" task_id: {task['id']}"
        ),
        "Status: pending",
        f"- task_id: {task['id']}  agent: research-agent  status: pending",
        "Cancelled the task.",
    ]
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "cancelled"},
    ]


def _zumis_answers(database: Engine) -> list[str]:
    """What Zumi's thread's transcript holds of Zumi's answers, oldest first"""
    return [
        row["content"]
        for row in _rows(
            database,
            "SELECT messages.content FROM messages JOIN threads"
            " ON threads.id = messages.thread_id WHERE threads.kind = 'general'"
            " AND messages.role = 'assistant' ORDER BY messages.created_at",
        )
    ]


def test_a_wake_that_hits_a_dropped_database_connection_goes_back_to_the_queue(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = _DroppingZumiModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(client, 3)
        [woken] = _rows(
            database, "SELECT id FROM runs WHERE client_id = 'harness-wake'"
        )
        [wake] = [run for run in _core_runs(client) if run.run_id == woken["id"]]

    assert (wake.status, wake.attempt) == (RunStatus.success, 2)
    assert _zumis_answers(database)[1:] == ["Your plan is ready."]


def test_a_wake_with_no_news_ends_without_zumis_model_while_a_task_starts_running(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _StallingChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        researched = pool.submit(_decide, client, realm, database, {"type": "approve"})
        assert RESEARCH_STALLED.wait(10)
        _publish_wake(database)
        _wake_runs(database, 2)
        deadline = time.monotonic() + 10
        while RunStatus.running in {
            run.status for run in _core_runs(client) if run.graph_id == "zumi"
        }:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        woken = len(zumi.requests)
        RESEARCH_MAY_GO_ON.set()
        researched.result(10)
        _settled(client, 6)
        runs = _runs(client, database)

    assert woken == 1
    assert get_notification_metadata(zumi.requests[1][-1])["data"]["status"] == (
        "success"
    )
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
        {"client_id": "harness-wake", "status": "success"},
    ]


def test_a_task_start_a_takeover_runs_again_starts_no_second_task(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(
        replies=[
            _call(
                "start_async_task", description=QUESTION, subagent_type="research-agent"
            ),
            AIMessage("I've started it."),
        ]
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    started = AsyncTasksMiddleware._start
    died = threading.Event()

    async def start(
        self: AsyncTasksMiddleware,
        description: str,
        subagent_type: str,
        runtime: ToolRuntime,
    ) -> Any:
        """Starts the task as Zumi's tool does, but then hangs the first time, as a
        process that died before the tool's checkpoint"""
        answer = await started(self, description, subagent_type, runtime)
        if not died.is_set():
            died.set()
            await asyncio.Event().wait()
        return answer

    monkeypatch.setattr(AsyncTasksMiddleware, "_start", start)

    dying = _app(zumi, research, browser)
    dying.__enter__()
    pool = ThreadPoolExecutor()
    pool.submit(_run, dying, realm, QUESTION)
    assert died.wait(10)
    _waiting(dying)
    crash(dying, monkeypatch)
    pool.shutdown(wait=False, cancel_futures=True)
    with _app(zumi, research, browser) as client:
        _settled(client, 3)
        runs = _runs(client, database)

    tasks = _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
    assert len(tasks) == 1
    assert [m.text for m in zumi.requests[-1] if m.type == "tool"] == [
        f"Started the task. task_id: {tasks[0]['id']}"
    ]
    assert [run for run in runs if run["client_id"] != "harness-wake"] == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
    ]


def test_a_deep_research_message_a_takeover_runs_again_starts_no_second_task(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    started = research_mode_middleware.start_research_task
    died = threading.Event()

    async def start_research_task(*args: Any) -> Any:
        """Starts the task as deep research mode does, but then hangs the first time,
        as a process that died before the turn's checkpoint"""
        task = await started(*args)
        if not died.is_set():
            died.set()
            await asyncio.Event().wait()
        return task

    monkeypatch.setattr(
        research_mode_middleware, "start_research_task", start_research_task
    )

    dying = _app(zumi, research, browser)
    dying.__enter__()
    pool = ThreadPoolExecutor()
    pool.submit(_run, dying, realm, QUESTION, mode="deep_research")
    assert died.wait(10)
    _waiting(dying)
    crash(dying, monkeypatch)
    pool.shutdown(wait=False, cancel_futures=True)
    with _app(zumi, research, browser) as client:
        _settled(client, 3)
        runs = _runs(client, database)
        runs = _runs(client, database)

    assert len(_rows(database, "SELECT id FROM threads WHERE kind = 'research'")) == 1
    assert _zumis_answers(database) == [deep_research_started(), "Your plan is ready."]
    assert runs == [
        {"client_id": "zumi-channel", "status": "success"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "success"},
    ]


async def test_a_task_started_twice_for_the_same_key_starts_one_run(
    sessions: async_sessionmaker[AsyncSession], runner: Runner
) -> None:
    parent = await get_or_create_thread(sessions, uuid4(), ThreadKind.general, None)

    tasks = [
        await async_tasks.start_research_task(
            sessions, runner, parent.id, QUESTION, [], "run/call"
        )
        for _ in range(2)
    ]

    assert tasks[0]["task_id"] == tasks[1]["task_id"]
    assert [task["status"] for task in tasks] == ["pending", "pending"]
    assert len((await runner.runtime.runs.list()).runs) == 1
