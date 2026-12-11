import re
import threading
import time
from collections.abc import Iterator
from typing import Any, override

import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    get_notification_metadata,
)
from langchain_core.outputs import ChatResult
from sqlalchemy import Engine

from src.agents.zumi.research_mode_middleware import DEEP_RESEARCH_STARTED
from src.core.config import BrowserServer
from tests.agents.zumi import test_zumi
from tests.agents.zumi.test_zumi import _app, _call, _humans, _run, _system
from tests.app.agui.test_router import _rows, _text, _thread
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

QUESTION = "Who wrote the first program?"
browser = test_zumi.browser
RESEARCH_MAY_ANSWER = threading.Event()
"""Lets the research agent's held model answer"""


@pytest.fixture(autouse=True)
def held() -> Iterator[None]:
    """A research agent that answers only once a test lets it, and at the test's
    end"""
    RESEARCH_MAY_ANSWER.clear()
    yield
    RESEARCH_MAY_ANSWER.set()


class _HeldChatModel(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        assert RESEARCH_MAY_ANSWER.wait(10)
        return super()._generate(*args, **kwargs)


class _TaskChatModel(ScriptedChatModel):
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
            for match in re.finditer(r"task_id: ([0-9a-f-]{36})", message.text)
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
    """Waits until runs runs were recorded and none is running"""
    deadline = time.monotonic() + 15
    while True:
        statuses = _rows(database, "SELECT status FROM runs")
        if len(statuses) >= runs and {"status": "running"} not in statuses:
            return
        assert time.monotonic() < deadline, statuses
        time.sleep(0.05)


def test_deep_research_mode_starts_a_background_task_that_tells_zumi_when_it_ends(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Your research is done: Ada.")])
    research = _HeldChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, QUESTION, mode="deep_research")
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 3)
        thread = _thread(client, realm, "zumi")
        transcript = client.get(
            f"/zumi/threads/{thread}/messages", headers=realm.headers()
        ).json()

    told = zumi.requests[0][-1]
    task_id = str(
        _rows(database, "SELECT id FROM threads WHERE agent = 'sothoth'")[0]["id"]
    )
    assert _text(events) == DEEP_RESEARCH_STARTED
    assert len(zumi.requests) == 1
    assert isinstance(told, HumanMessage)
    assert get_notification_metadata(told) == {
        "source": "async_subagent",
        "data": {
            "task_id": task_id,
            "agent_name": "research-agent",
            "status": "success",
            "run_id": told.additional_kwargs["lc_data"]["run_id"],
        },
    }
    assert "<status>success</status>" in told.text
    assert "Ada Lovelace, in 1843." in told.text
    assert "sothoth" not in told.text.lower()
    assert _humans(research, 0) == [QUESTION]
    assert "The user asked for deep research" in _system(research, 0)
    assert [(m["role"], m["content"]) for m in transcript] == [
        ("user", QUESTION),
        ("assistant", DEEP_RESEARCH_STARTED),
        ("assistant", "Your research is done: Ada."),
    ]
    assert _rows(
        database,
        "SELECT agent, kind, parent_thread_id = :zumi AS started_by_zumi"
        " FROM threads ORDER BY created_at",
        zumi=thread,
    ) == [
        {"agent": "zumi", "kind": "general", "started_by_zumi": None},
        {"agent": "sothoth", "kind": "deep_research", "started_by_zumi": True},
    ]
    assert _rows(
        database, "SELECT client_id, status FROM runs ORDER BY created_at"
    ) == [
        {"client_id": "zumi-channel", "status": "finished"},
        {"client_id": "harness", "status": "finished"},
        {"client_id": "harness", "status": "finished"},
    ]


def test_zumi_starts_lists_and_follows_up_a_task_with_deepagents_tools(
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
            AIMessage("Asked."),
        ]
    )
    research = _HeldChatModel(
        replies=[AIMessage("Ada Lovelace, in 1843."), AIMessage("In 1843.")]
    )

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, QUESTION)
        RESEARCH_MAY_ANSWER.set()
        _settled(database, 5)

    tools = [m.text for m in zumi.requests[-1] if m.type == "tool"]
    assert _text(events) == "I've started it."
    assert tools[0].startswith("Started the task. task_id: ")
    assert re.fullmatch(
        r"- task_id: [0-9a-f-]{36}  agent: research-agent  status: success", tools[1]
    )
    assert tools[2] == "Sent the follow-up."
    assert _humans(research, 1)[-1] == "In which year?"
    assert _rows(database, "SELECT count(*) AS threads FROM threads") == [
        {"threads": 2}
    ]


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

    assert [m.text for m in zumi.requests[3] if m.type == "tool"][-1] == (
        "Cancelled the task."
    )
    assert _rows(
        database,
        "SELECT runs.status FROM runs JOIN threads ON threads.id = runs.thread_id"
        " WHERE threads.agent = 'sothoth'",
    ) == [{"status": "cancelled"}]
