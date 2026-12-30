from typing import override
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import Engine

from src.agents.research_off import RESEARCH_OFF
from src.core.config import BrowserServer
from tests.agents.zumi import test_approvals, test_async_tasks, test_zumi
from tests.agents.zumi.test_approvals import (
    EMAIL,
    _answer,
    _cards,
    _send,
    _statuses,
    _streamed,
)
from tests.agents.zumi.test_async_tasks import (
    RESEARCH_MAY_ANSWER,
    WRITE_PLAN,
    _decide,
    _HeldChatModel,
    _settled,
)
from tests.agents.zumi.test_capabilities import _prefer, _spent
from tests.agents.zumi.test_zumi import (
    HandingOverChatModel,
    McpServer,
    UncallableChatModel,
    _app,
    _call,
    _humans,
    _run,
)
from tests.conftest import (
    DATABASE_URL,
    Realm,
    RememberingStore,
    ScriptedChatModel,
)
from tests.features.conftest import _events, _rows, _text, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

api = test_zumi.api
browser = test_zumi.browser
mcp = test_zumi.mcp
mail_mcp = test_approvals.mail_mcp
held = test_async_tasks.held

OVER = (
    "You've reached your daily limit of $5.00. You can raise it in Usage, or carry on "
    "after it resets."
)


@pytest.mark.parametrize(
    "props",
    [{}, {"mode": "research"}, {"mode": "deep_research"}, {"source": "schedule"}],
    ids=["normal", "research", "deep_research", "schedule"],
)
def test_a_message_over_the_daily_limit_is_answered_before_anything_paid(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    props: dict[str, object],
):
    uncalled = UncallableChatModel(replies=[])
    memory = RememberingStore()
    _spent(database, "5")

    with _app(uncalled, uncalled, browser, memory, tagger=uncalled) as client:
        events = _run(client, realm, "I know Kubernetes. What is on today?", **props)
        transcript = client.get(
            f"/threads/{_thread(client, realm)}/messages", headers=realm.headers()
        ).json()

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == OVER
    assert [m["content"] for m in transcript] == [
        "I know Kubernetes. What is on today?",
        OVER,
    ]
    assert (memory.queries, memory.retained, mcp.ran) == ([], [], [])
    assert _rows(database, "SELECT kind FROM threads") == [{"kind": "general"}]


@pytest.mark.parametrize(("kind", "subject"), [("note", "ai"), ("research", None)])
def test_a_note_or_research_thread_over_the_daily_limit_gets_the_same_reply(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    kind: str,
    subject: str | None,
):
    uncalled = UncallableChatModel(replies=[])
    memory = RememberingStore()
    _spent(database, "5")

    with _app(uncalled, uncalled, browser, memory, tagger=uncalled) as client:
        thread = _thread(client, realm, kind, subject)
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": thread,
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Explain this"}],
            },
        )

    events = [event for _, event in _events(response)]
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == OVER
    assert (memory.queries, memory.retained) == ([], [])
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": OVER}
    ]


def test_raising_the_limit_lets_the_next_message_through(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello.")])
    memory = RememberingStore()
    _spent(database, "5")

    with _app(zumi, UncallableChatModel(replies=[]), browser, memory) as client:
        _prefer(client, realm, dailyLimit=2.5)
        refused = _run(client, realm, "Hi")
        _prefer(client, realm, dailyLimit=5.01)
        answered = _run(client, realm, "Hi again")

    assert "daily limit of $2.50." in _text(refused)
    assert _text(answered) == "Hello."
    assert _humans(zumi, 0) == ["Hi", "Hi again"]
    assert [text for _, text in memory.retained] == ["Hi again"]


@pytest.mark.parametrize(
    ("mode", "reply"), [("research", RESEARCH_OFF), ("normal", OVER)]
)
def test_with_research_off_only_a_research_turn_says_so_over_the_limit(
    database: Engine, realm: Realm, browser: BrowserServer, mode: str, reply: str
):
    uncalled = UncallableChatModel(replies=[])
    _spent(database, "5")

    with _app(uncalled, uncalled, browser, tagger=uncalled) as client:
        _prefer(client, realm, capabilitiesOff=["research"])
        events = _run(client, realm, "Who wrote the first program?", mode=mode)

    assert _text(events) == reply


def test_a_reply_that_runs_when_the_limit_is_reached_finishes(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    class SpendingChatModel(ScriptedChatModel):
        @override
        def _generate(self, *args: object, **kwargs: object):
            if not self.requests:
                _spent(database, "5")
            return super()._generate(*args, **kwargs)

    zumi = SpendingChatModel(
        replies=[_call("list_events", day="today"), AIMessage("A dentist at 3.")]
    )

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        running = _run(client, realm, "What is on today?")
        after = _run(client, realm, "And tomorrow?")

    assert mcp.ran == ["list_events"]
    assert _text(running) == "A dentist at 3."
    assert _text(after) == OVER


def test_an_action_that_waits_still_runs_over_the_limit_once_allowed(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent it.")])

    with test_approvals._app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _spent(database, "5")
        allowed = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        after = _run(client, realm, "Thanks")

    assert mail_mcp.ran == ["sent ali@example.com: Running 15 minutes late."]
    assert _text(allowed) == "Sent it."
    assert _text(after) == OVER


def test_a_new_message_over_the_limit_replaces_the_action_that_waits(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL)])

    with test_approvals._app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        _spent(database, "5")
        events = _run(client, realm, "Make it shorter")
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == []
    assert _text(events) == OVER
    assert statuses == ["replaced"]


def _planned(client: TestClient, realm: Realm, database: Engine) -> None:
    """Starts deep research and lets its plan reach the user"""
    _run(client, realm, "Who wrote the first program?", mode="deep_research")
    RESEARCH_MAY_ANSWER.set()
    _settled(database, 3)


def test_a_waiting_plan_does_not_start_over_the_limit_and_its_news_comes_after(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("It didn't start.")]
    )
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _planned(client, realm, database)
        _spent(database, "5")
        started = _decide(client, realm, database, {"type": "approve"})
        _settled(database, 5)
        silent = len(zumi.requests)
        _prefer(client, realm, dailyLimit=6)
        told = _run(client, realm, "How is it going?")
        transcript = client.get(
            f"/threads/{_thread(client, realm)}/messages", headers=realm.headers()
        ).json()

    assert _text(started) == OVER
    assert started[-1]["type"] == "RUN_FINISHED"
    assert len(research.requests) == 1
    assert silent == 1
    assert _text(told) == "It didn't start."
    assert OVER in "".join(_humans(zumi, 1))
    assert OVER not in [m["content"] for m in transcript]


def test_a_waiting_plan_can_be_discarded_over_the_limit(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _planned(client, realm, database)
        _spent(database, "5")
        discarded = _decide(client, realm, database, {"type": "reject"})
        _settled(database, 5)

    assert discarded[-1]["outcome"]["type"] == "cancelled"
    assert len(research.requests) == 1
