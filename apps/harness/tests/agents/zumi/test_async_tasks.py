import asyncio
import re
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from typing import Any, override
from uuid import UUID, uuid4

import pytest
from ag_ui.core import RunAgentInput
from fastapi.testclient import TestClient
from langchain.tools import ToolRuntime
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    get_notification_metadata,
)
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.sothoth.deep_research import discarded
from src.agents.zumi import async_tasks, research_mode_middleware
from src.agents.zumi.async_tasks import AsyncTasksMiddleware
from src.agents.zumi.research_mode_middleware import deep_research_started
from src.app.agui import events
from src.app.agui.runner import WAKE_CLIENT, Runner
from src.core.config import BrowserServer, get_settings
from src.infrastructure.persistence import (
    ParentThread,
    RunExists,
    RunStatus,
    ThreadKind,
    create_run,
    get_or_create_thread,
)
from tests.agents.zumi import test_zumi
from tests.agents.zumi.test_zumi import (
    HandingOverChatModel,
    Hub,
    ZumiApiStandIn,
    _app,
    _call,
    _humans,
    _run,
    _system,
)
from tests.app.agui.test_router import Event, _events, _rows, _text, _thread
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel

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
hub = test_zumi.hub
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


def _settled(database: Engine, runs: int) -> None:
    """Waits until exactly runs runs were recorded and none is pending or running"""
    deadline = time.monotonic() + 15
    while True:
        statuses = _rows(database, "SELECT status FROM runs")
        if len(statuses) == runs and not any(
            row["status"] in ("pending", "running") for row in statuses
        ):
            return
        assert time.monotonic() < deadline, statuses
        time.sleep(0.05)


def _waiting(database: Engine) -> None:
    """Waits until a run waits for the user"""
    deadline = time.monotonic() + 15
    while not _rows(database, "SELECT id FROM runs WHERE status = 'interrupted'"):
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _first(listed: list[ParentThread]) -> ParentThread:
    """The first parent thread a sweep listed, once one did"""
    deadline = time.monotonic() + 10
    while not listed:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return listed[0]


def _decide(
    client: TestClient, realm: Realm, database: Engine, decision: dict[str, object]
) -> list[Event]:
    """Answers the deep research plan waiting for the user with decision, as the
    client does, streaming the run that goes on"""
    waiting = _rows(
        database,
        "SELECT runs.id, runs.thread_id FROM runs"
        " JOIN threads ON threads.id = runs.thread_id"
        " WHERE threads.kind = 'research' AND runs.status = 'interrupted'"
        " ORDER BY runs.created_at",
    )[0]
    asked = _events(
        client.get(f"/sothoth/runs/{waiting['id']}/events", headers=realm.headers())
    )
    return [
        event
        for _, event in _events(
            client.post(
                "/sothoth",
                headers=realm.headers(),
                json={
                    "threadId": str(waiting["thread_id"]),
                    "runId": str(uuid4()),
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": asked[-1][1]["outcome"]["interrupts"][0][
                                "id"
                            ],
                            "status": "resolved",
                            "payload": decision,
                        }
                    ],
                },
            )
        )
    ]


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
        _settled(database, 3)
        waiting_list = client.get("/sothoth/deep-research", headers=realm.headers())
        strangers_list = client.get(
            "/sothoth/deep-research", headers=realm.headers(sub=str(uuid4()))
        )
        researched = _decide(client, realm, database, {"type": "approve"})
        _settled(database, 5)
        ended_list = client.get("/sothoth/deep-research", headers=realm.headers())
        thread = _thread(client, realm, "zumi")
        transcript = client.get(
            f"/zumi/threads/{thread}/messages", headers=realm.headers()
        ).json()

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
        "runId": _rows(database, "SELECT id FROM runs WHERE status = 'interrupted'")[0][
            "id"
        ],
        "status": "awaiting_approval",
        "question": QUESTION,
        "elapsedS": 0,
        "steps": 2,
        "stepsDone": 0,
        "round": 0,
        "maxRounds": 3,
        "note": "history/first-program.md",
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
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def _listed_in_round(
    client: TestClient, realm: Realm, round_: int
) -> list[dict[str, Any]]:
    """The caller's deep research listing once its first entry reached round_, which
    the run's events may record after the model is called"""
    deadline = time.monotonic() + 10
    while True:
        listed = client.get("/sothoth/deep-research", headers=realm.headers()).json()
        if listed and listed[0]["round"] == round_:
            return listed
        assert time.monotonic() < deadline, listed
        time.sleep(0.05)


def test_a_deep_research_run_whose_replica_died_still_reports_to_zumi(
    database: Engine, realm: Realm, browser: BrowserServer
):
    dying = _app(
        HandingOverChatModel(replies=[AIMessage("Your plan is ready.")]),
        _StallingChatModel(replies=[WRITE_PLAN, MARK_FIRST]),
        browser,
    )
    zumi = HandingOverChatModel(replies=[AIMessage("Your report is done.")])
    research = ScriptedChatModel(replies=[MARK_FIRST, MARK_SECOND, AIMessage(REPORT)])

    with dying as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 3)
        pool.submit(_decide, client, realm, database, {"type": "approve"})
        assert RESEARCH_STALLED.wait(10)
        running = _listed_in_round(client, realm, 1)
        client.portal.call(dying.app.state.runner.stop)
        with database.begin() as connection:
            connection.execute(
                text("UPDATE run_owners SET heartbeat_at = now() - interval '1 hour'")
            )
        with _app(zumi, research, browser):
            _settled(database, 5)
        RESEARCH_MAY_GO_ON.set()

    done = zumi.requests[0][-1]
    assert [(e["status"], e["round"], e["steps"], e["stepsDone"]) for e in running] == [
        ("running", 1, 2, 0)
    ]
    assert get_notification_metadata(done)["data"]["status"] == "success"
    assert REPORT in done.text
    assert _rows(
        database,
        "SELECT messages.content FROM messages JOIN threads"
        " ON threads.id = messages.thread_id WHERE threads.kind = 'research'"
        " AND messages.role = 'assistant'",
    ) == [{"content": SHOWN}]
    assert [
        row["status"]
        for row in _rows(database, "SELECT status FROM runs ORDER BY created_at")
    ] == ["finished", "interrupted", "finished", "finished", "finished"]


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
        _settled(database, 3)
        refused = _decide(client, realm, database, empty_plan)
        _settled(database, 4)
        listed = client.get("/sothoth/deep-research", headers=realm.headers()).json()
        _decide(client, realm, database, {"type": "approve"})
        _settled(database, 6)

    assert refused[-1]["type"] == "RUN_ERROR"
    assert refused[-1]["code"] == "invalid_resume"
    assert [(entry["status"], entry["steps"]) for entry in listed] == [
        ("awaiting_approval", 2)
    ]
    assert REPORT in zumi.requests[-1][-1].text
    assert [
        get_notification_metadata(request[-1])["data"]["status"]
        for request in zumi.requests
    ] == ["waiting", "success"]
    assert [
        row["status"]
        for row in _rows(database, "SELECT status FROM runs ORDER BY created_at")
    ] == ["finished", "interrupted", "finished", "interrupted", "finished", "finished"]


def test_a_plan_zumi_wasnt_told_of_yet_is_told_after_a_decision_that_doesnt_fit(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    woken = Runner._wake
    may_wake = threading.Event()

    async def wake(self: Runner, parent: ParentThread) -> None:
        """Wakes as the runner does once the test lets it"""
        if may_wake.is_set():
            await woken(self, parent)

    monkeypatch.setattr(Runner, "_wake", wake)

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(database, 2)
        refused = _decide(
            client,
            realm,
            database,
            {
                "type": "edit",
                "edited_action": {
                    "name": "write_research_plan",
                    "args": {"sub_questions": [], "note": "history/first-program.md"},
                },
            },
        )
        _settled(database, 3)
        may_wake.set()
        client.portal.call(client.app.state.runner._wake_owed)
        _settled(database, 4)

    assert refused[-1]["code"] == "invalid_resume"
    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert [
        row["status"]
        for row in _rows(database, "SELECT status FROM runs ORDER BY created_at")
    ] == ["finished", "interrupted", "interrupted", "finished"]


def test_a_task_that_ends_while_zumi_is_busy_wakes_zumi_once_its_run_ends(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = _HeldZumiModel(
        replies=[AIMessage("Hello."), AIMessage("Your plan is ready.")]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])
    woken = Runner._wake
    tried = threading.Event()

    async def wake(self: Runner, parent: ParentThread) -> None:
        """Wakes as the runner does, telling the test once it tried"""
        await woken(self, parent)
        tried.set()

    monkeypatch.setattr(Runner, "_wake", wake)
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__SWEEP_S", "0.2")
    get_settings.cache_clear()

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION, mode="deep_research")
        greeted = pool.submit(_run, client, realm, "Hello")
        assert ZUMI_CALLED.wait(10)
        RESEARCH_MAY_ANSWER.set()
        assert tried.wait(10)
        ZUMI_MAY_ANSWER.set()
        greeted.result(10)
        _settled(database, 4)

    assert [_text(greeted.result())] == ["Hello."]
    assert get_notification_metadata(zumi.requests[1][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_the_sweep_never_reloads_zumis_state_for_news_its_run_already_heard(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = _HeldZumiModel(
        replies=[_call("list_async_tasks"), AIMessage("Your plan is ready.")]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])
    loaded = AsyncPostgresSaver.aget_tuple
    loads: list[str] = []

    async def aget_tuple(self: AsyncPostgresSaver, config: Any) -> Any:
        """Loads as the saver does, noting each thread it loads"""
        loads.append(config["configurable"]["thread_id"])
        return await loaded(self, config)

    monkeypatch.setattr(AsyncPostgresSaver, "aget_tuple", aget_tuple)
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__SWEEP_S", "0.1")
    get_settings.cache_clear()

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        zumis_thread = _thread(client, realm, "zumi")
        _run(client, realm, QUESTION, mode="deep_research")
        greeted = pool.submit(_run, client, realm, "Hello")
        assert ZUMI_CALLED.wait(10)
        RESEARCH_MAY_ANSWER.set()
        _waiting(database)
        ZUMI_MAY_ANSWER.set()
        greeted.result(10)
        _settled(database, 3)
        heard = loads.count(zumis_thread)
        time.sleep(1)
        swept = loads.count(zumis_thread)

    assert [m.text for m in zumi.requests[1] if m.type == "tool"][-1].endswith(
        "status: waiting"
    )
    assert swept == heard
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "zumi-channel", "status": "finished"},
    ]


def test_a_wake_listed_before_zumis_run_heard_its_news_starts_no_run(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Hi, and your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    woken = Runner._wake
    listed: list[ParentThread] = []

    async def listing(self: Runner, parent: ParentThread) -> None:
        """Notes the news a sweep listed, and wakes no one yet"""
        listed.append(parent)

    monkeypatch.setattr(Runner, "_wake", listing)

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(database, 2)
        _run(client, realm, "Hello")
        client.portal.call(woken, client.app.state.runner, _first(listed))
        _settled(database, 3)

    assert len(zumi.requests) == 1
    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "zumi-channel", "status": "finished"},
    ]


def test_a_parent_another_process_woke_is_not_woken_again(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Again.")]
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    woken = Runner._wake
    listed: list[ParentThread] = []

    async def listing(self: Runner, parent: ParentThread) -> None:
        """Notes the news a sweep listed, and wakes no one yet"""
        listed.append(parent)

    monkeypatch.setattr(Runner, "_wake", listing)

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(database, 2)
        for _ in range(2):
            client.portal.call(woken, client.app.state.runner, _first(listed))
            _settled(database, 3)

    assert len(zumi.requests) == 1
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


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
        _settled(database, 3)

    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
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
            "/zumi",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, "zumi"),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Hello"}],
            },
        )
        ZUMI_MAY_ANSWER.set()

    assert response.status_code == 200
    assert _text([event for _, event in _events(response)]) == (
        "Hi, and your plan is ready."
    )
    told, asked = [m for m in zumi.requests[0] if m.type == "human"][-2:]
    assert get_notification_metadata(told)["data"]["status"] == "waiting"
    assert asked.text == "Hello"
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "finished"},
    ]


def test_the_users_message_takes_zumis_thread_from_a_wake_started_while_it_waited(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = _HeldZumiModel(replies=[AIMessage("Hi, and your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    cancelled = Runner.cancel_and_wait
    rewoken = threading.Event()

    async def cancel_and_wait(self: Runner, *run: Any) -> bool:
        """Cancels as the runner does, but the first time starts another wake on the
        thread before the user's run is recorded, as another run's end could"""
        ended = await cancelled(self, *run)
        if not rewoken.is_set():
            rewoken.set()
            async with self._engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO task_notifications (run_id)"
                        " SELECT id FROM runs WHERE status = 'interrupted'"
                    )
                )
            await self._wake_owed()
        return ended

    monkeypatch.setattr(Runner, "cancel_and_wait", cancel_and_wait)

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION, mode="deep_research")
        assert ZUMI_CALLED.wait(10)
        greeted = pool.submit(_run, client, realm, "Hello")
        deadline = time.monotonic() + 15
        while not greeted.done() and not _rows(
            database,
            "SELECT id FROM runs WHERE client_id = 'zumi-channel'"
            " AND status = 'running'",
        ):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        ZUMI_MAY_ANSWER.set()
        answer = _text(greeted.result(10))
        _settled(database, 6)

    assert rewoken.is_set()
    assert answer == "Hi, and your plan is ready."
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "cancelled"},
        {"client_id": "harness-wake", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_runs_the_harness_starts_neither_ask_the_zumi_api_for_a_run_token_nor_end_there(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    hub: Hub,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        asked = str(_run(client, realm, QUESTION, mode="deep_research")[0]["runId"])
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 3)

    assert set(api.asked) == {asked}
    assert [run_id for run_id, _, _ in api.registered] == [asked]
    assert api.ended == {asked}


def test_a_harness_run_taken_over_unreadable_ends_but_not_at_the_zumi_api(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    hub: Hub,
):
    dying = _app(HandingOverChatModel(replies=[]), _HeldChatModel(replies=[]), browser)
    zumi = HandingOverChatModel(replies=[AIMessage("The research failed.")])

    with dying as client:
        asked = str(_run(client, realm, QUESTION, mode="deep_research")[0]["runId"])
        client.portal.call(dying.app.state.runner.stop)
        with database.begin() as connection:
            connection.execute(
                text(
                    "DELETE FROM run_owners USING runs"
                    " WHERE runs.id = run_id AND client_id = 'harness'"
                )
            )
            connection.execute(
                text("UPDATE runs SET input = '{}' WHERE client_id = 'harness'")
            )
        with _app(zumi, ScriptedChatModel(replies=[]), browser):
            _settled(database, 3)

    assert _rows(
        database, "SELECT client_id, status, error_code FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished", "error_code": None},
        {"client_id": "harness", "status": "error", "error_code": "storage_error"},
        {"client_id": "harness-wake", "status": "finished", "error_code": None},
    ]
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
        _settled(database, 3)
        _decide(client, realm, database, {"type": "reject"})
        _settled(database, 5)

    told = zumi.requests[1][-1]
    assert get_notification_metadata(told)["data"]["status"] == "cancelled"
    assert [m.text for m in zumi.requests[2] if m.type == "tool"][-1].endswith(
        "status: cancelled"
    )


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
        _settled(database, 3)

    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "error"
    )
    assert _rows(
        database, "SELECT client_id, status, error_code FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished", "error_code": None},
        {"client_id": "harness", "status": "error", "error_code": "plan_refused"},
        {"client_id": "harness-wake", "status": "finished", "error_code": None},
    ]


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
        _settled(database, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(database, 5)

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
        _settled(database, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(database, 5)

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
        _settled(database, 3)
        _decide(client, realm, database, {"type": "approve"})
        _settled(database, 5)
        _run(client, realm, "Ask it in which year")
        assert RESEARCH_STALLED.wait(10)
        [listed] = client.get("/sothoth/deep-research", headers=realm.headers()).json()
        [since] = _rows(
            database,
            "SELECT extract(epoch FROM now() - max(runs.created_at)) AS s FROM runs"
            " JOIN threads ON threads.id = runs.thread_id"
            " WHERE threads.kind = 'research'",
        )
        RESEARCH_MAY_GO_ON.set()
        _settled(database, 8)

    assert (listed["status"], listed["question"]) == ("running", "In which year?")
    assert (listed["steps"], listed["round"], listed["note"]) == (None, None, None)
    assert listed["elapsedS"] <= since["s"]


def test_a_research_mode_question_is_researched_while_a_notification_waits(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    async def busy_parent(self: Runner, parent: ParentThread) -> None:
        """Stands in for a wake that finds Zumi's thread busy"""

    monkeypatch.setattr(Runner, "_wake", busy_parent)
    research = _HeldChatModel(
        replies=[WRITE_PLAN, AIMessage("Charles Babbage designed it.")]
    )

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 2)
        _run(client, realm, "Who designed the Analytical Engine?", mode="research")

    assert _humans(research, 1) == ["Who designed the Analytical Engine?"]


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
        _settled(database, 3)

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
        _settled(database, 3)
        owed = _rows(database, "SELECT run_id FROM task_notifications")
        RESEARCH_MAY_ANSWER.set()

    assert len(zumi.requests) == 4
    assert owed == []
    assert [m.text for m in zumi.requests[3] if m.type == "tool"][-1] == (
        "Cancelled the task."
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "finished"},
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
        _settled(database, 2)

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
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "cancelled"},
    ]


def test_a_task_zumi_cancelled_after_a_sweep_listed_its_end_wakes_no_one(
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
            AIMessage("I've started it."),
            _call("cancel_async_task", task_id="TASK"),
            AIMessage("Cancelled."),
            AIMessage("It was cancelled."),
        ]
    )
    research = _HeldChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])
    woken = Runner._wake
    waited = Runner.cancel_and_wait
    listed: list[ParentThread] = []

    async def listing(self: Runner, parent: ParentThread) -> None:
        """Notes the news a sweep listed, and wakes no one yet"""
        listed.append(parent)

    async def cancel_and_wait(self: Runner, *run: Any) -> bool:
        """Cancels as the runner does, then lets a sweep list the news before
        cancel_async_task reads the task"""
        ended = await waited(self, *run)
        await self._wake_owed()
        return ended

    monkeypatch.setattr(Runner, "_wake", listing)
    monkeypatch.setattr(Runner, "cancel_and_wait", cancel_and_wait)

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION)
        _run(client, realm, "Cancel it")
        _settled(database, 3)
        for parent in listed:
            client.portal.call(woken, client.app.state.runner, parent)
        _settled(database, 3)
        RESEARCH_MAY_ANSWER.set()

    assert listed
    assert len(zumi.requests) == 4
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "finished"},
    ]


def test_a_wake_whose_process_died_before_zumi_heard_its_news_still_tells_zumi(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    worked = Runner._work
    dropped = threading.Event()

    def work(self: Runner, *args: Any, client_id: str, **kwargs: Any) -> None:
        """Works as the runner does, but drops the first wake run, as a process that
        died before the run reached Zumi's model"""
        if client_id == WAKE_CLIENT and not dropped.is_set():
            dropped.set()
            return
        worked(self, *args, client_id=client_id, **kwargs)

    monkeypatch.setattr(Runner, "_work", work)
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__SWEEP_S", "0.2")
    get_settings.cache_clear()

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        assert dropped.wait(10)
        owed = _rows(
            database,
            "SELECT task_notifications.claimed_by = runs.id AS claimed"
            " FROM task_notifications, runs WHERE runs.client_id = 'harness-wake'",
        )
        with database.begin() as connection:
            connection.execute(
                text(
                    "UPDATE run_owners SET heartbeat_at = now() - interval '1 hour'"
                    " FROM runs WHERE runs.id = run_id"
                    " AND client_id = 'harness-wake'"
                )
            )
        _settled(database, 3)

    assert owed == [{"claimed": True}]
    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def _take_over_wakes(database: Engine) -> None:
    """Marks the running wake runs as their process's last sign of life an hour ago"""
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE run_owners SET heartbeat_at = now() - interval '1 hour'"
                " FROM runs WHERE runs.id = run_id AND client_id = 'harness-wake'"
            )
        )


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


def test_a_wake_whose_process_died_after_zumi_answered_ends_with_that_answer(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    taking_over = HandingOverChatModel(replies=[])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    worked = Runner._work
    ended = events._end
    wakes: set[str] = set()
    died = threading.Event()

    def work(self: Runner, served: Any, turn: Any, *args: Any, **kwargs: Any) -> None:
        """Works as the runner does, noting each wake run"""
        if kwargs["client_id"] == WAKE_CLIENT:
            wakes.add(turn.run_id)
        worked(self, served, turn, *args, **kwargs)

    async def end(
        connection: Any, owner: str, run_id: str, tally: Any, event: Any
    ) -> bool:
        """Ends as the runner does, but hangs at the first wake's end, as a process
        that died once Zumi answered"""
        if run_id in wakes and not died.is_set():
            died.set()
            await asyncio.Event().wait()
        return await ended(connection, owner, run_id, tally, event)

    monkeypatch.setattr(Runner, "_work", work)
    monkeypatch.setattr(events, "_end", end)

    dying = _app(zumi, research, browser)
    with dying as client:
        _run(client, realm, QUESTION, mode="deep_research")
        assert died.wait(10)
        client.portal.call(dying.app.state.runner.stop)
        _take_over_wakes(database)
        with _app(taking_over, research, browser):
            _settled(database, 3)

    assert taking_over.requests == []
    assert _zumis_answers(database) == [deep_research_started(), "Your plan is ready."]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_a_wake_with_no_news_whose_process_died_at_its_end_repeats_no_answer(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    worked = Runner._work
    ended = events._end
    wakes: set[str] = set()
    armed = threading.Event()
    died = threading.Event()

    def work(self: Runner, served: Any, turn: Any, *args: Any, **kwargs: Any) -> None:
        """Works as the runner does, noting each wake run"""
        if kwargs["client_id"] == WAKE_CLIENT:
            wakes.add(turn.run_id)
        worked(self, served, turn, *args, **kwargs)

    async def end(
        connection: Any, owner: str, run_id: str, tally: Any, event: Any
    ) -> bool:
        """Ends as the runner does, but hangs at the end of the first wake once armed,
        as a process that died there"""
        if armed.is_set() and run_id in wakes and not died.is_set():
            died.set()
            await asyncio.Event().wait()
        return await ended(connection, owner, run_id, tally, event)

    monkeypatch.setattr(Runner, "_work", work)
    monkeypatch.setattr(events, "_end", end)

    dying = _app(zumi, research, browser)
    with dying as client:
        _run(client, realm, QUESTION, mode="deep_research")
        _settled(database, 3)
        armed.set()
        with database.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO task_notifications (run_id)"
                    " SELECT id FROM runs WHERE status = 'interrupted'"
                )
            )
        client.portal.call(dying.app.state.runner._wake_owed)
        assert died.wait(10)
        client.portal.call(dying.app.state.runner.stop)
        _take_over_wakes(database)
        with _app(zumi, research, browser):
            _settled(database, 4)

    assert len(zumi.requests) == 1
    assert _zumis_answers(database) == [deep_research_started(), "Your plan is ready."]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_a_wake_whose_process_died_in_a_tool_call_goes_on_from_it(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(
        replies=[_call("list_async_tasks"), AIMessage("Your plan is ready.")]
    )
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    listed = AsyncTasksMiddleware._list
    died = threading.Event()

    async def list_tasks(
        self: AsyncTasksMiddleware, runtime: ToolRuntime, status_filter: Any = None
    ) -> Any:
        """Lists as Zumi's tool does, but hangs the first time, as a process that died
        in the tool call"""
        if not died.is_set():
            died.set()
            await asyncio.Event().wait()
        return await listed(self, runtime, status_filter)

    monkeypatch.setattr(AsyncTasksMiddleware, "_list", list_tasks)

    dying = _app(zumi, research, browser)
    with dying as client:
        _run(client, realm, QUESTION, mode="deep_research")
        assert died.wait(10)
        client.portal.call(dying.app.state.runner.stop)
        _take_over_wakes(database)
        with _app(zumi, research, browser):
            _settled(database, 3)

    assert len(zumi.requests) == 2
    assert [m.text for m in zumi.requests[1] if m.type == "tool"][-1].endswith(
        "status: waiting"
    )
    assert _zumis_answers(database) == [deep_research_started(), "Your plan is ready."]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def _stall_the_first_pull(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Makes the first look AsyncTasksMiddleware takes at Zumi's tasks once it has
    one hang, and returns what is set once it does"""
    looked = async_tasks.moved_on
    stalled = threading.Event()

    async def moved_on(engine: Any, tasks: Any) -> Any:
        """Looks as AsyncTasksMiddleware does, but hangs the first time it has a
        task"""
        if tasks and not stalled.is_set():
            stalled.set()
            await asyncio.Event().wait()
        return await looked(engine, tasks)

    monkeypatch.setattr(async_tasks, "moved_on", moved_on)
    return stalled


def test_a_wake_a_research_question_cancels_before_it_hears_its_news_wakes_zumi_again(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(
        replies=[WRITE_PLAN, AIMessage("Charles Babbage designed it.")]
    )
    stalled = _stall_the_first_pull(monkeypatch)

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        assert stalled.wait(10)
        _run(client, realm, "Who designed the Analytical Engine?", mode="research")
        _settled(database, 5)

    assert _humans(research, 1) == ["Who designed the Analytical Engine?"]
    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "cancelled"},
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_a_wake_that_died_too_long_ago_to_resume_before_it_heard_its_news_wakes_zumi_again(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    stalled = _stall_the_first_pull(monkeypatch)

    dying = _app(zumi, research, browser)
    with dying as client:
        _run(client, realm, QUESTION, mode="deep_research")
        assert stalled.wait(10)
        client.portal.call(dying.app.state.runner.stop)
        with database.begin() as connection:
            connection.execute(
                text(
                    "UPDATE run_owners SET heartbeat_at = now() - interval '1 hour'"
                    " FROM runs WHERE runs.id = run_id"
                    " AND client_id = 'harness-wake'"
                )
            )
            connection.execute(
                text(
                    "UPDATE runs SET created_at = now() - interval '1 day',"
                    " started_at = now() - interval '1 day'"
                    " WHERE client_id = 'harness-wake'"
                )
            )
        with _app(zumi, research, browser):
            _settled(database, 4)

    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert _rows(
        database, "SELECT client_id, status, error_code FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "harness-wake", "status": "error", "error_code": "timeout"},
        {"client_id": "zumi-channel", "status": "finished", "error_code": None},
        {"client_id": "harness", "status": "interrupted", "error_code": None},
        {"client_id": "harness-wake", "status": "finished", "error_code": None},
    ]


def test_a_wake_that_fails_before_it_hears_its_news_owes_it_again_until_the_sweep(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    async def moved_on(engine: Any, tasks: Any) -> Any:
        """Fails as a look at Zumi's tasks would with Postgres gone"""
        raise RuntimeError("Postgres went away")

    monkeypatch.setattr(async_tasks, "moved_on", moved_on)

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        deadline = time.monotonic() + 10
        while not _rows(
            database,
            "SELECT id FROM runs WHERE client_id = 'harness-wake' AND status = 'error'",
        ):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        time.sleep(1)
        wakes = _rows(
            database, "SELECT status FROM runs WHERE client_id = 'harness-wake'"
        )
        owed = _rows(database, "SELECT claimed_by FROM task_notifications")

    assert wakes == [{"status": "error"}]
    assert owed == [{"claimed_by": None}]


def test_a_wake_that_keeps_failing_before_it_hears_its_news_leaves_it_to_zumis_next_turn(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Hi, and your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])
    looked = async_tasks.moved_on
    failing = threading.Event()
    failing.set()

    async def moved_on(engine: Any, tasks: Any) -> Any:
        """Fails as a look at Zumi's tasks would with a checkpoint it can't read, until
        the test lets it look"""
        if failing.is_set():
            raise RuntimeError("the checkpoint can't be read")
        return await looked(engine, tasks)

    monkeypatch.setattr(async_tasks, "moved_on", moved_on)
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__SWEEP_S", "0.1")
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__MAX_WAKE_ATTEMPTS", "2")
    get_settings.cache_clear()

    with _app(zumi, research, browser) as client:
        _run(client, realm, QUESTION, mode="deep_research")
        deadline = time.monotonic() + 10
        while (
            len(
                _rows(
                    database,
                    "SELECT id FROM runs"
                    " WHERE client_id = 'harness-wake' AND status = 'error'",
                )
            )
            < 2
        ):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        time.sleep(1)
        wakes = _rows(
            database, "SELECT status FROM runs WHERE client_id = 'harness-wake'"
        )
        owed = _rows(
            database, "SELECT claimed_by, wake_attempts FROM task_notifications"
        )
        failing.clear()
        _run(client, realm, "Hello")
        _settled(database, 5)
        left = _rows(database, "SELECT run_id FROM task_notifications")

    assert wakes == [{"status": "error"}, {"status": "error"}]
    assert owed == [{"claimed_by": None, "wake_attempts": 2}]
    assert len(zumi.requests) == 1
    assert _humans(zumi, 0)[-2] == "Hello"
    assert get_notification_metadata(zumi.requests[0][-1])["data"]["status"] == (
        "waiting"
    )
    assert left == []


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
        _settled(database, 3)
        researched = pool.submit(_decide, client, realm, database, {"type": "approve"})
        assert RESEARCH_STALLED.wait(10)
        with database.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO task_notifications (run_id)"
                    " SELECT id FROM runs WHERE status = 'interrupted'"
                )
            )
        client.portal.call(client.app.state.runner._wake_owed)
        deadline = time.monotonic() + 10
        while _rows(
            database,
            "SELECT id FROM runs WHERE client_id = 'harness-wake'"
            " AND status = 'running'",
        ):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        woken = len(zumi.requests)
        RESEARCH_MAY_GO_ON.set()
        researched.result(10)
        _settled(database, 6)

    assert woken == 1
    assert get_notification_metadata(zumi.requests[1][-1])["data"]["status"] == (
        "success"
    )
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


def test_zumi_gets_the_report_of_a_task_that_ends_while_it_cancels_it(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = _TaskChatModel(
        replies=[
            AIMessage("Your plan is ready."),
            _call("cancel_async_task", task_id="TASK"),
            AIMessage("It had already finished."),
        ]
    )
    research = _StallingChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    async def cancel_and_wait(
        self: Runner, agent: str, thread_id: str, run_id: str, wait_s: float
    ) -> bool:
        """Lets the task's run finish in place of cancelling it, and waits for its
        end"""
        RESEARCH_MAY_GO_ON.set()
        async with aclosing(self.events(run_id, sys.maxsize)) as events:
            async for _ in events:
                pass
        return True

    monkeypatch.setattr(Runner, "cancel_and_wait", cancel_and_wait)

    with _app(zumi, research, browser) as client, ThreadPoolExecutor() as pool:
        _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 3)
        researched = pool.submit(_decide, client, realm, database, {"type": "approve"})
        assert RESEARCH_STALLED.wait(10)
        _run(client, realm, "Cancel it")
        researched.result(10)
        _settled(database, 5)

    answer = [m.text for m in zumi.requests[2] if m.type == "tool"][-1]
    assert answer.startswith("The task is success, so there is nothing to cancel.")
    assert REPORT in answer
    assert len(zumi.requests) == 3
    assert [
        row["client_id"]
        for row in _rows(database, "SELECT client_id FROM runs ORDER BY created_at")
    ] == ["zumi-channel", "harness", "harness-wake", "zumi-channel", "zumi-channel"]


def _take_over_zumi(database: Engine) -> None:
    """Marks Zumi's running user runs as their process's last sign of life an hour
    ago"""
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE run_owners SET heartbeat_at = now() - interval '1 hour'"
                " FROM runs WHERE runs.id = run_id AND client_id = 'zumi-channel'"
            )
        )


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
    with dying as client, ThreadPoolExecutor() as pool:
        streamed = pool.submit(_run, client, realm, QUESTION)
        assert died.wait(10)
        _waiting(database)
        client.portal.call(dying.app.state.runner.stop)
        _take_over_zumi(database)
        with _app(zumi, research, browser):
            streamed.result(15)
            _settled(database, 2)

    tasks = _rows(database, "SELECT id FROM threads WHERE kind = 'research'")
    assert len(tasks) == 1
    assert [m.text for m in zumi.requests[-1] if m.type == "tool"] == [
        f"Started the task. task_id: {tasks[0]['id']}"
    ]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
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
    with dying as client, ThreadPoolExecutor() as pool:
        streamed = pool.submit(_run, client, realm, QUESTION, mode="deep_research")
        assert died.wait(10)
        _waiting(database)
        client.portal.call(dying.app.state.runner.stop)
        _take_over_zumi(database)
        with _app(zumi, research, browser):
            streamed.result(15)
            _settled(database, 3)

    assert len(_rows(database, "SELECT id FROM threads WHERE kind = 'research'")) == 1
    assert _zumis_answers(database) == [deep_research_started(), "Your plan is ready."]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "interrupted"},
        {"client_id": "harness-wake", "status": "finished"},
    ]


async def test_a_task_another_process_started_at_the_same_moment_counts_as_started(
    engine: AsyncEngine,
) -> None:
    parent = await get_or_create_thread(engine, uuid4(), ThreadKind.general, None)

    async def start_run(
        agent: str, thread: UUID, user_id: UUID, turn: RunAgentInput, text: str | None
    ) -> None:
        """Finds the run another process just queued"""
        await create_run(
            engine,
            thread,
            "harness",
            turn,
            text,
            RunStatus.pending,
            agent,
            events.run_started(agent, turn),
        )
        raise RunExists(thread)

    task = await async_tasks.start_research_task(
        engine, start_run, parent.id, "Who wrote the first program?", [], "run/call"
    )

    assert task["status"] == "pending"
