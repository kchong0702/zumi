import time
from typing import override
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.middlewares.research_off import RESEARCH_OFF
from src.agents.zumi.middlewares.daily_limit_middleware import DailyLimitMiddleware
from src.core.config import BrowserServer, get_settings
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
    MARK_FIRST,
    MARK_SECOND,
    REPORT,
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
    USER,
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


def _handled(database: Engine) -> None:
    """Waits until no wake is left to handle"""
    for _ in range(100):
        if not _rows(database, "SELECT id FROM outbox WHERE subject = 'threads.wake'"):
            return
        time.sleep(0.1)
    raise AssertionError("a wake is left")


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
    assert statuses == ["expired"]


def _planned(client: TestClient, realm: Realm, database: Engine) -> None:
    """Starts deep research and lets its plan reach the user"""
    _run(client, realm, "Who wrote the first program?", mode="deep_research")
    RESEARCH_MAY_ANSWER.set()
    _settled(client, 3)


@pytest.mark.parametrize(
    "decision",
    [
        {"type": "approve"},
        {
            "type": "edit",
            "edited_action": {
                "name": "write_research_plan",
                "args": {"sub_questions": ["When?"], "note": "history/first.md"},
            },
        },
        {"type": "respond", "message": "Only ask when"},
    ],
    ids=["start", "start edited", "change"],
)
def test_a_waiting_plan_refused_over_the_limit_keeps_waiting_as_it_was(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    decision: dict[str, object],
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _HeldChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client:

        def waiting() -> dict[str, object]:
            """The listed plan, without the time it has waited"""
            [listed] = client.get("/deep-research", headers=realm.headers()).json()
            return {**listed, "elapsedS": 0}

        _planned(client, realm, database)
        before = waiting()
        _spent(database, "5")
        refused = [_decide(client, realm, database, decision) for _ in range(2)]
        _settled(client, 5)
        after = waiting()
        transcript = client.get(
            f"/threads/{before['threadId']}/messages", headers=realm.headers()
        ).json()
        asked_while_over = (len(research.requests), len(zumi.requests))
        _prefer(client, realm, dailyLimit=6)
        researched = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 7)
        _handled(database)

    assert [_text(events) for events in refused] == [OVER, OVER]
    assert [events[-1]["type"] for events in refused] == ["RUN_FINISHED"] * 2
    assert before["status"] == "awaiting_approval"
    assert after == before
    assert [m["content"] for m in transcript if m["role"] == "assistant"] == [OVER] * 2
    assert asked_while_over == (1, 1)
    assert _text(researched).endswith(REPORT)
    assert REPORT in _humans(zumi, 1)[-1]
    assert OVER not in "".join(_humans(zumi, 1))


def test_a_message_over_the_limit_leaves_a_waiting_plan_to_be_started_later(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("Your report is done.")]
    )
    research = _HeldChatModel(
        replies=[WRITE_PLAN, MARK_FIRST, MARK_SECOND, AIMessage(REPORT)]
    )

    with _app(zumi, research, browser) as client:
        _planned(client, realm, database)
        [before] = client.get("/deep-research", headers=realm.headers()).json()
        _spent(database, "5")
        told = _run(client, realm, "Yes, start it")
        client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": before["threadId"],
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Start it"}],
            },
        )
        _settled(client, 6)
        [after] = client.get("/deep-research", headers=realm.headers()).json()
        paid = (len(research.requests), len(zumi.requests))
        _prefer(client, realm, dailyLimit=6)
        researched = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 8)

    assert _text(told) == OVER
    assert (after["status"], after["interruptId"]) == (
        "awaiting_approval",
        before["interruptId"],
    )
    assert paid == (1, 1)
    assert _text(researched).endswith(REPORT)


def test_with_research_off_a_waiting_plan_says_so_over_the_limit(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(
        replies=[AIMessage("Your plan is ready."), AIMessage("It didn't start.")]
    )

    with _app(zumi, _HeldChatModel(replies=[WRITE_PLAN]), browser) as client:
        _planned(client, realm, database)
        _spent(database, "5")
        _prefer(client, realm, capabilitiesOff=["research"])
        started = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)

    assert _text(started) == RESEARCH_OFF


def _next_day(database: Engine) -> None:
    """Makes the wakes that wait for the next day due"""
    with database.begin() as connection:
        due = connection.execute(
            text(
                "UPDATE outbox SET next_attempt_at = now() WHERE subject = 'threads.wake'"
                " AND next_attempt_at = date_trunc('day', now(), 'UTC') + '1 day'"
                " RETURNING pg_notify(current_schema() || '.run_wakes',"
                " message->>'runId')"
            )
        ).all()
    assert len(due) == 1


@pytest.mark.parametrize("heard", [False, True], ids=["not heard", "heard before"])
def test_zumi_tells_the_news_of_a_wake_over_the_limit_the_next_day_once(
    database: Engine, realm: Realm, browser: BrowserServer, heard: bool
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")] * 2)
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, "Who wrote the first program?", mode="deep_research")
        _spent(database, "5")
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        silent = len(zumi.requests)
        _prefer(client, realm, dailyLimit=6)
        if heard:
            _run(client, realm, "How is it going?")
        _next_day(database)
        _settled(client, 5 if heard else 4)
        _handled(database)
        transcript = client.get(
            f"/threads/{_thread(client, realm)}/messages", headers=realm.headers()
        ).json()

    assert silent == 0
    assert len(zumi.requests) == 1
    assert "waiting" in "".join(_humans(zumi, 0))
    assert [m["content"] for m in transcript][-1] == "Your plan is ready."
    assert OVER not in [m["content"] for m in transcript]


async def test_a_wake_after_a_message_the_user_stopped_stays_silent_over_the_limit(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    _spent(database, "5")
    thread = str(uuid4())
    wake = str(uuid4())
    zumi = create_agent(
        UncallableChatModel(replies=[]),
        middleware=[DailyLimitMiddleware(sessions, UUID(USER), get_settings().spend)],
    )

    ended = await zumi.ainvoke(
        {"messages": [HumanMessage("Never mind", id="stopped")]},
        {"configurable": {"thread_id": thread}, "metadata": {"run_id": wake}},
    )

    assert [message.text for message in ended["messages"]] == ["Never mind"]
    assert _rows(database, "SELECT message FROM outbox") == [
        {"message": {"threadId": thread, "runId": wake}}
    ]


def test_a_waiting_plan_can_be_discarded_over_the_limit(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _planned(client, realm, database)
        _spent(database, "5")
        discarded = _decide(client, realm, database, {"type": "reject"})
        _settled(client, 5)

    assert discarded[-1]["outcome"]["type"] == "cancelled"
    assert len(research.requests) == 1
