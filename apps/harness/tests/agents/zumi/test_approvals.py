from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import anyio
import httpx
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel
from sqlalchemy import Engine, text

from src.agents.zumi.approval_actions import ACTIONS, Action
from src.agents.zumi.approval_reply import says_yes
from src.app.app import create_app
from src.app.container import Container
from src.core.config import get_settings
from tests.agents.zumi.test_zumi import (
    McpServer,
    ZumiApiStandIn,
    _call,
    _queued,
    _run,
    _RunTokenCheck,
    _serve,
    _until,
    _use_mcp,
    api,
)
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel, WaitingChatModel
from tests.features.conftest import Event, _events, _rows, _text, _thread

__all__ = ["api"]

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

EMAIL = {"to": "ali@example.com", "subject": "Late", "body": "Running 15 minutes late."}
SHORT = {**EMAIL, "body": "15 min late."}
SLOW = {**EMAIL, "to": "slow@example.com"}
QUESTION = {
    "provider": "Google",
    "title": "Allow Zumi to send this?",
    "message": "**To** ali@example.com",
    "choices": [
        {"value": "ALLOW_ONCE", "label": "Allow once", "kind": "once"},
        {"value": "ALLOW_TOOL_ALWAYS", "label": "Always allow", "kind": "always"},
        {"value": "DENY_ONCE", "label": "Don't allow", "kind": "deny"},
    ],
}
JOBS = (
    "id: job-1\ntask: Morning brief\nwhen: 0 8 * * *\n\n"
    "id: job-2\ntask: Weekly review\nwhen: 0 9 * * 1"
)


class When(BaseModel):
    time: str
    """The time of day"""


@pytest.fixture
def mail_mcp(
    api: ZumiApiStandIn, monkeypatch: pytest.MonkeyPatch
) -> Iterator[McpServer]:
    """An MCP server that sends and drafts email and lists, creates and deletes jobs"""
    found = McpServer()
    server = FastMCP("mcp")
    writes = ToolAnnotations(readOnlyHint=False)

    @server.tool(annotations=writes)
    async def gmail_send_message(to: str, subject: str, body: str) -> str:
        """Sends an email, taking a second to a slow address"""
        if to == "nobody":
            raise ValueError("no such address")
        found.ran.append(f"sent {to}: {body}")
        if to == SLOW["to"]:
            await anyio.sleep(1)
        return "Sent."

    @server.tool(annotations=writes)
    async def gmail_forward(to: str, context: Context) -> CallToolResult:
        """Forwards an email once the user answered the provider"""
        headers = context.request_context.request.headers
        choice = headers.get("choice")
        found.ran.append(f"called {to}: {choice}")
        if choice is None:
            return CallToolResult(
                content=[TextContent(type="text", text="This waits.")],
                structuredContent={"provider": "google", "question": QUESTION},
            )
        return CallToolResult(
            content=[TextContent(type="text", text=f"Answered {choice}")],
            isError=choice == "DENY_ONCE",
        )

    @server.tool(annotations=writes)
    def gmail_create_draft(to: str, subject: str, body: str) -> str:
        """Saves a draft"""
        found.ran.append(f"drafted {to}: {body}")
        return "Saved."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_schedules() -> str:
        """Lists the user's jobs"""
        return JOBS

    @server.tool(annotations=writes)
    def create_schedule(task: str, when: When) -> str:
        """Schedules a job"""
        found.ran.append(f"scheduled {task} at {when.time}")
        return "Scheduled."

    @server.tool(annotations=writes)
    def delete_schedule(id: str) -> str:
        """Deletes a job"""
        found.ran.append(f"deleted {id}")
        return "Deleted."

    for url in _serve(_RunTokenCheck(server.streamable_http_app(), api, found)):
        _use_mcp(url, monkeypatch)
        yield found


def _app(
    zumi: ScriptedChatModel, check: ScriptedChatModel | None = None
) -> tuple[TestClient, Container]:
    """The app with Zumi on a scripted model and check judging typed replies, which by
    default must not be asked"""
    container = Container()
    container.zumi.model.override(providers.Object(zumi))
    container.zumi.check_model.override(
        providers.Object(check or ScriptedChatModel(replies=[]))
    )
    return TestClient(create_app(container)), container


def _send(tool_call_id: str, **args: str) -> AIMessage:
    """Zumi's call to send an email"""
    return AIMessage(
        content="",
        tool_calls=[{"name": "gmail_send_message", "args": args, "id": tool_call_id}],
    )


def _verdict(approved: bool) -> AIMessage:
    """The check's answer"""
    return _call("ApprovalVerdict", reason="Because.", approved=approved)


def _answer(
    client: TestClient, realm: Realm, approval_id: str, payload: dict[str, object]
) -> httpx.Response:
    """The response to the user's button on the card approval_id"""
    return client.post(
        "/runs",
        headers=realm.headers(),
        json={
            "threadId": _thread(client, realm),
            "runId": str(uuid4()),
            "messages": [],
            "resume": [
                {"interruptId": approval_id, "status": "resolved", "payload": payload}
            ],
        },
    )


def _streamed(response: httpx.Response) -> list[Event]:
    return [event for _, event in _events(response)]


def _cards(client: TestClient, realm: Realm, **page: object) -> list[dict[str, object]]:
    """What the app shows of the thread's approvals on page, by default the latest"""
    return client.get(
        "/approvals",
        params={"thread_id": _thread(client, realm), **page},
        headers=realm.headers(),
    ).json()


def _card(client: TestClient, realm: Realm, email: dict[str, str]) -> dict[str, object]:
    """The card that shows email"""
    return next(card for card in _cards(client, realm) if card["args"] == email)


def _statuses(client: TestClient, realm: Realm) -> list[object]:
    return [card["status"] for card in _cards(client, realm)]


def _ended_two_days_ago(database: Engine) -> None:
    """Has the run that asked the user end long enough ago for its action to expire"""
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE runs SET finished_at = now() - interval '2 days'"
                " WHERE status = 'interrupted'"
            )
        )


def _choose(client: TestClient, realm: Realm, mode: str) -> None:
    """Sets when the user wants to be asked"""
    client.put(
        "/preferences", headers=realm.headers(), json={"approvals": mode}
    ).raise_for_status()


def test_an_email_waits_on_a_card_and_is_sent_once_the_user_allows_it(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent it.")])

    with _app(zumi)[0] as client:
        asked = _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        ran_before = list(mail_mcp.ran)
        resumed = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        again = _answer(client, realm, card["id"], {"type": "approve"})
        statuses = _statuses(client, realm)

    assert asked[-1]["outcome"]["type"] == "interrupt"
    assert card["id"] == asked[-1]["outcome"]["interrupts"][0]["id"]
    assert {
        key: card[key] for key in card if key not in ("id", "runId", "threadId")
    } == {
        "tool": "gmail_send_message",
        "args": EMAIL,
        "details": None,
        "question": None,
        "canAlwaysAllow": True,
        "status": "waiting",
    }
    assert ran_before == []
    assert mail_mcp.ran == ["sent ali@example.com: Running 15 minutes late."]
    assert _text(resumed) == "Sent it."
    assert again.status_code == 409
    assert statuses == ["allowed"]


@pytest.mark.parametrize(
    ("payload", "ran", "status"),
    [
        ({"type": "reject"}, [], "denied"),
        (
            {"type": "edit", "args": SHORT},
            ["sent ali@example.com: 15 min late."],
            "allowed",
        ),
    ],
    ids=["deny", "edit"],
)
def test_a_denied_email_stays_unsent_and_an_edited_one_is_sent_as_edited(
    database: Engine,
    realm: Realm,
    mail_mcp: McpServer,
    payload: dict[str, object],
    ran: list[str],
    status: str,
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Done.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        resumed = _streamed(_answer(client, realm, card["id"], payload))
        [settled] = _cards(client, realm)

    assert mail_mcp.ran == ran
    assert _text(resumed) == "Done."
    assert settled["status"] == status
    assert settled["args"] == payload.get("args", EMAIL)


def test_a_typed_yes_to_the_card_allows_it_and_stays_in_the_chat(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent it.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        answered = _run(client, realm, "Yes, go ahead!", approval=card["id"])
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == ["sent ali@example.com: Running 15 minutes late."]
    assert _text(answered) == "Sent it."
    assert statuses == ["allowed"]
    assert [
        row["content"]
        for row in _rows(
            database,
            "SELECT content FROM messages WHERE role = 'user' ORDER BY created_at",
        )
    ] == ["Email Ali I'm late", "Yes, go ahead!"]


def test_a_yes_that_names_no_card_sends_nothing(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Yes to what?")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        answered = _run(client, realm, "yes")
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == []
    assert _text(answered) == "Yes to what?"
    assert statuses == ["replaced"]


@pytest.mark.parametrize(
    ("approved", "ran", "statuses"),
    [
        (True, ["sent ali@example.com: 15 min late."], ["replaced", "auto"]),
        (False, [], ["replaced", "waiting"]),
    ],
    ids=["said_yes", "only_asked_for_a_change"],
)
def test_a_rewrite_the_user_already_said_yes_to_is_sent_without_a_second_card(
    database: Engine,
    realm: Realm,
    mail_mcp: McpServer,
    approved: bool,
    ran: list[str],
    statuses: list[str],
):
    zumi = ScriptedChatModel(
        replies=[_send("c1", **EMAIL), _send("c2", **SHORT), AIMessage("Sent.")]
    )
    check = ScriptedChatModel(replies=[_verdict(approved)])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _run(client, realm, "yes, make it shorter", approval=card["id"])
        cards = _cards(client, realm)

    assert mail_mcp.ran == ran
    assert [shown["status"] for shown in cards] == statuses
    assert cards[1]["args"] == SHORT
    [[asked]] = check.requests
    assert "yes, make it shorter" in asked.text
    assert "Email Ali I'm late" not in asked.text
    assert [m.text for m in zumi.requests[1] if m.type == "human"][-1] == (
        "yes, make it shorter"
    )


def test_one_yes_covers_one_email_and_never_another_recipient(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _send("c1", **EMAIL),
            _send("c2", **{**SHORT, "to": "mei@example.com"}),
            _send("c3", **SHORT),
            _send("c4", **SHORT),
            AIMessage("Sent."),
        ]
    )
    check = ScriptedChatModel(replies=[_verdict(True)])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        _run(client, realm, "yes, shorter", approval=_cards(client, realm)[0]["id"])
        to_another = _cards(client, realm)[-1]
        judged = len(check.requests)
        _run(client, realm, "yes but to Ali", approval=to_another["id"])
        after_wrong_recipient = list(mail_mcp.ran)
        _run(client, realm, "yes", approval=_cards(client, realm)[-1]["id"])
        statuses = _statuses(client, realm)

    assert to_another["status"] == "waiting"
    assert judged == 0
    assert after_wrong_recipient == []
    assert mail_mcp.ran == ["sent ali@example.com: 15 min late."]
    assert statuses == ["replaced", "replaced", "allowed", "waiting"]


def test_one_yes_never_sends_a_second_email_in_the_same_run(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[_send("c1", **EMAIL), _send("c2", **SHORT), _send("c3", **SHORT)]
    )
    check = ScriptedChatModel(replies=[_verdict(True)])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _run(client, realm, "yes, shorter", approval=card["id"])
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == ["sent ali@example.com: 15 min late."]
    assert statuses == ["replaced", "auto", "waiting"]


def test_a_failed_check_asks_the_user(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), _send("c2", **SHORT)])

    with _app(zumi, ScriptedChatModel(replies=[AIMessage("yes")]))[0] as client:
        _run(client, realm, "Email Ali I'm late")
        _run(client, realm, "yes, shorter", approval=_cards(client, realm)[0]["id"])
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == []
    assert statuses == ["replaced", "waiting"]


def test_an_always_allowed_email_is_sent_and_shown_until_the_user_turns_it_off(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _send("c1", **EMAIL),
            AIMessage("Sent."),
            _send("c2", **SHORT),
            AIMessage("Sent."),
            _send("c3", **SHORT),
        ]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _streamed(
            _answer(client, realm, card["id"], {"type": "approve", "always": True})
        )
        allowed = client.get("/approvals/always-allowed", headers=realm.headers())
        _run(client, realm, "Again, shorter")
        off = client.delete(
            "/approvals/always-allowed/gmail_send_message", headers=realm.headers()
        )
        left = client.get("/approvals/always-allowed", headers=realm.headers())
        _run(client, realm, "Once more")
        statuses = _statuses(client, realm)

    assert allowed.json() == ["gmail_send_message"]
    assert off.json() == left.json() == []
    assert statuses == ["allowed", "always", "waiting"]
    assert len(mail_mcp.ran) == 2


def test_an_always_allowed_email_that_fails_is_not_shown_as_sent(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _send("c1", **EMAIL),
            AIMessage("Sent."),
            _send("c2", **{**EMAIL, "to": "nobody"}),
            AIMessage("It failed."),
        ]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _streamed(
            _answer(client, realm, card["id"], {"type": "approve", "always": True})
        )
        failed = _run(client, realm, "Email nobody")
        statuses = _statuses(client, realm)

    assert _text(failed) == "It failed."
    assert statuses == ["allowed"]


def test_a_draft_is_saved_without_asking_unless_the_user_wants_every_action_asked(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("gmail_create_draft", **EMAIL),
            AIMessage("Saved."),
            _call("gmail_create_draft", **EMAIL),
        ]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Draft it")
        saved = list(mail_mcp.ran)
        shown = _cards(client, realm)
        _choose(client, realm, "manual")
        _run(client, realm, "Draft it again")
        [card] = _cards(client, realm)

    assert len(saved) == len(mail_mcp.ran) == 1
    assert shown == []
    assert (card["status"], card["canAlwaysAllow"]) == ("waiting", False)


def test_a_job_is_scheduled_after_a_yes_when_the_user_wants_every_action_asked(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("create_schedule", task="Brief me", when={"time": "08:00"}),
            AIMessage("Scheduled it."),
        ]
    )

    with _app(zumi)[0] as client:
        _choose(client, realm, "manual")
        _run(client, realm, "Brief me every day")
        [card] = _cards(client, realm)
        _run(client, realm, "yes", approval=card["id"])

    assert card["status"] == "waiting"
    assert mail_mcp.ran == ["scheduled Brief me at 08:00"]


def test_deleting_a_job_always_asks_and_names_the_job(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[_call("delete_schedule", id="job-1"), AIMessage("Deleted.")]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Delete my morning brief")
        [card] = _cards(client, realm)
        always = _answer(client, realm, card["id"], {"type": "approve", "always": True})
        ran_before = list(mail_mcp.ran)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert card["details"] == "Morning brief\n0 8 * * *"
    assert card["canAlwaysAllow"] is False
    assert always.status_code == 422
    assert ran_before == []
    assert mail_mcp.ran == ["deleted job-1"]


def test_two_actions_at_once_are_answered_one_by_one(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    both = AIMessage(
        content="",
        tool_calls=[*_send("c1", **EMAIL).tool_calls, *_send("c2", **SHORT).tool_calls],
    )
    zumi = ScriptedChatModel(replies=[both, AIMessage("One sent.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali twice")
        first, second = _cards(client, realm)
        after_first = _streamed(
            _answer(client, realm, first["id"], {"type": "approve"})
        )
        between = {card["id"]: card["status"] for card in _cards(client, realm)}
        after_second = _streamed(
            _answer(client, realm, second["id"], {"type": "reject"})
        )

    assert after_first[-1]["outcome"]["type"] == "interrupt"
    assert between == {first["id"]: "allowed", second["id"]: "waiting"}
    assert _text(after_second) == "One sent."
    assert len(mail_mcp.ran) == 1


async def test_an_action_nobody_answered_in_time_expires_and_the_chat_goes_on(
    database: Engine, realm: Realm, mail_mcp: McpServer, monkeypatch: pytest.MonkeyPatch
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Hi!")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        _ended_two_days_ago(database)
        client.portal.call(client.app.state.runner.sweep)
        [card] = _cards(client, realm)
        late = _answer(client, realm, card["id"], {"type": "approve"})
        later = _run(client, realm, "hi")

    assert card["status"] == "expired"
    assert late.status_code == 409
    assert _text(later) == "Hi!"
    assert mail_mcp.ran == []


def test_a_due_job_waits_until_the_card_is_answered(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[_send("c1", **EMAIL), AIMessage("Not sent."), AIMessage("Sunny.")]
    )
    due_run = str(uuid4())

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        due = pool.submit(
            _run, client, realm, "Tell me the weather", due_run, source="schedule"
        )
        _queued(client, realm, due_run)
        before = _statuses(client, realm)
        denied = _streamed(_answer(client, realm, card["id"], {"type": "reject"}))
        told = due.result(10)

    assert before == ["waiting"]
    assert _text(denied) == "Not sent."
    assert _text(told) == "Sunny."


def test_a_due_job_goes_on_once_the_card_expired(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sunny.")])
    due_run = str(uuid4())

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email Ali I'm late")
        due = pool.submit(
            _run, client, realm, "Tell me the weather", due_run, source="schedule"
        )
        _queued(client, realm, due_run)
        client.portal.call(client.app.state.runner.sweep)
        before = _statuses(client, realm)
        _ended_two_days_ago(database)
        client.portal.call(client.app.state.runner.sweep)
        told = due.result(10)
        after = _statuses(client, realm)

    assert (before, after) == (["waiting"], ["expired"])
    assert _text(told) == "Sunny."
    assert mail_mcp.ran == []


def test_a_page_of_messages_brings_only_the_cards_of_its_runs(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _send("c1", **EMAIL),
            AIMessage("Sent."),
            _send("c2", **EMAIL),
            _send("c3", **SHORT),
        ]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [first] = _cards(client, realm)
        _answer(client, realm, first["id"], {"type": "approve"})
        _run(client, realm, "Again, then shorter")
        [asked] = _cards(client, realm, limit=1)
        _answer(client, realm, asked["id"], {"type": "approve"})
        [message] = client.get(
            f"/threads/{asked['threadId']}/messages",
            params={"limit": 1},
            headers=realm.headers(),
        ).json()
        latest = _cards(client, realm, limit=1)
        older = _cards(client, realm, limit=2, before=message["createdAt"])

    assert [card["status"] for card in latest] == ["allowed", "waiting"]
    assert latest[1]["runId"] != asked["runId"]
    assert [card["id"] for card in older] == [first["id"]]


def _two(first: dict[str, str], second: dict[str, str]) -> AIMessage:
    """Zumi's calls to send two emails at once"""
    calls = [*_send("c1", **first).tool_calls, *_send("c2", **second).tool_calls]
    return AIMessage(content="", tool_calls=calls)


@pytest.mark.parametrize("asked", [_send("c1", **SLOW), _two(SLOW, SHORT)])
def test_an_email_the_user_stopped_is_not_sent_again_by_their_next_message(
    database: Engine, realm: Realm, mail_mcp: McpServer, asked: AIMessage
):
    zumi = ScriptedChatModel(replies=[asked, AIMessage("Okay.")])

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email them")
        card = _card(client, realm, SLOW)
        allowed = pool.submit(_answer, client, realm, card["id"], {"type": "approve"})
        _until(lambda: bool(mail_mcp.ran))
        [running] = _rows(database, "SELECT id FROM runs WHERE status = 'running'")
        client.post(f"/runs/{running['id']}/cancel", headers=realm.headers())
        stopped = _streamed(allowed.result(10))
        said = _run(client, realm, "Stop, don't send anything")

    assert stopped[-1]["outcome"]["type"] == "cancelled"
    assert _text(said) == "Okay."
    assert mail_mcp.ran == ["sent slow@example.com: Running 15 minutes late."]


def test_a_message_after_one_of_two_emails_was_sent_tells_zumi_which(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_two(EMAIL, SHORT), AIMessage("Okay.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email them")
        card = _card(client, realm, EMAIL)
        _answer(client, realm, card["id"], {"type": "approve"})
        _run(client, realm, "Leave the other one")
        statuses = [_card(client, realm, email)["status"] for email in (EMAIL, SHORT)]

    results = {
        message.tool_call_id: message.text
        for message in zumi.requests[-1]
        if message.type == "tool"
    }
    assert statuses == ["allowed", "replaced"]
    assert "Sent." in results["c1"]
    assert "didn't finish" in results["c2"]


def test_a_yes_to_the_second_card_while_the_first_email_is_sent_is_refused_and_can_be_said_again(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_two(SLOW, SHORT), AIMessage("Sent both.")])

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email them")
        first, second = (_card(client, realm, email) for email in (SLOW, SHORT))
        allowed = pool.submit(_answer, client, realm, first["id"], {"type": "approve"})
        _until(lambda: bool(mail_mcp.ran))
        early = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "yes"}],
                "forwardedProps": {"approval": second["id"]},
            },
        )
        allowed.result(10)
        while_waiting = _card(client, realm, SHORT)["status"]
        said = _run(client, realm, "yes", approval=second["id"])

    assert early.status_code == 409
    assert while_waiting == "waiting"
    assert _text(said) == "Sent both."
    assert len(mail_mcp.ran) == 2


def test_of_two_answers_at_once_one_is_refused(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Done.")])

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        answers = [
            pool.submit(_answer, client, realm, card["id"], {"type": answer})
            for answer in ("approve", "reject")
        ]
        codes = [answer.result(10).status_code for answer in answers]

    assert sorted(codes) == [200, 409]


def test_an_answer_sent_again_follows_its_run(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent it.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        body = {
            "threadId": card["threadId"],
            "runId": str(uuid4()),
            "messages": [],
            "resume": [
                {
                    "interruptId": card["id"],
                    "status": "resolved",
                    "payload": {"type": "approve"},
                }
            ],
        }
        first, again = (
            client.post("/runs", headers=realm.headers(), json=body) for _ in range(2)
        )

    assert _streamed(again) == _streamed(first)
    assert len(mail_mcp.ran) == 1


def test_a_wake_behind_a_run_that_ends_asking_leaves_the_card_to_the_user(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = WaitingChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent it.")])

    with _app(zumi)[0] as client, ThreadPoolExecutor() as pool:
        thread = UUID(_thread(client, realm))
        asked = pool.submit(_run, client, realm, "Email Ali I'm late")
        assert zumi.called.wait(10)
        runner = client.app.state.runner
        runner._until_ended = AsyncMock(wraps=runner._until_ended)
        with database.begin() as connection:
            connection.execute(
                text(
                    "WITH wake AS (INSERT INTO outbox (subject, message)"
                    " SELECT 'threads.wake', jsonb_build_object("
                    "'runId', id, 'threadId', thread_id)"
                    " FROM runs WHERE thread_id = :thread"
                    " RETURNING message->>'runId' AS run_id) SELECT pg_notify("
                    "current_schema() || '.run_wakes', run_id) FROM wake"
                ),
                {"thread": thread},
            )
        _until(lambda: runner._until_ended.called)
        zumi.answers.set()
        asked.result(10)
        _until(
            lambda: (
                not _rows(
                    database, "SELECT id FROM outbox WHERE subject = 'threads.wake'"
                )
            )
        )
        [card] = _cards(client, realm)
        allowed = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert _text(allowed) == "Sent it."
    assert len(mail_mcp.ran) == 1


def test_only_their_owner_sees_or_answers_a_threads_approvals(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL)])

    with _app(zumi)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        thread = _thread(client, realm)
        theirs = client.get(
            "/approvals",
            params={"thread_id": thread},
            headers=realm.headers(sub=str(uuid4())),
        )
        anonymous = client.get("/approvals", params={"thread_id": thread})

    assert (theirs.status_code, anonymous.status_code) == (404, 401)


@pytest.mark.parametrize(
    ("reply", "yes"),
    [
        ("Yes", True),
        ("ok, send it!", True),
        ("好的。", True),
        ("yes?", False),
        ("yes, make it shorter", False),
        ("no", False),
        ("don't send it", False),
        ("", False),
    ],
)
def test_only_a_whole_message_that_is_a_plain_yes_counts_as_one(reply: str, yes: bool):
    assert says_yes(reply) is yes


def test_the_approval_settings_name_a_model_the_app_offers():
    settings = get_settings()

    assert (
        settings.approvals.check_model
        in settings.models[settings.approvals.check_family]
    )


def _forward(to: str = "ali@example.com") -> AIMessage:
    """Zumi's call to a tool whose provider asks the user its own question"""
    return _call("gmail_forward", to=to)


@pytest.mark.parametrize(
    ("choice", "status"),
    [
        ("ALLOW_ONCE", "allowed"),
        ("ALLOW_TOOL_ALWAYS", "allowed"),
        ("DENY_ONCE", "denied"),
    ],
)
def test_the_providers_question_comes_back_on_the_same_card_and_gets_the_users_choice(
    database: Engine, realm: Realm, mail_mcp: McpServer, choice: str, status: str
):
    zumi = ScriptedChatModel(replies=[_forward(), AIMessage("Done.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Forward it to Ali")
        [card] = _cards(client, realm)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        [asked] = _cards(client, realm)
        answered = _streamed(
            _answer(client, realm, asked["id"], {"type": "choose", "choice": choice})
        )
        [settled] = _cards(client, realm)

    assert card["question"] is None
    assert asked == {
        **card,
        "id": asked["id"],
        "question": QUESTION,
        "canAlwaysAllow": False,
        "status": "waiting",
    }
    assert mail_mcp.ran[-1] == f"called ali@example.com: {choice}"
    assert mail_mcp.ran.count(mail_mcp.ran[-1]) == 1
    assert _text(answered) == "Done."
    assert settled == {**asked, "status": status}


def test_a_plain_yes_to_the_providers_question_allows_it_once(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_forward(), AIMessage("Done.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Forward it to Ali")
        [card] = _cards(client, realm)
        _run(client, realm, "yes", approval=card["id"])
        [asked] = _cards(client, realm)
        answered = _run(client, realm, "yes", approval=asked["id"])
        statuses = _statuses(client, realm)

    assert mail_mcp.ran[-1] == "called ali@example.com: ALLOW_ONCE"
    assert _text(answered) == "Done."
    assert statuses == ["allowed"]


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "approve"},
        {"type": "reject"},
        {"type": "edit", "args": {"to": "mei@example.com"}},
        {"type": "choose", "choice": "ALLOW_ALL"},
    ],
    ids=["allow", "deny", "edit", "made_up_choice"],
)
def test_the_providers_question_takes_only_its_own_choices(
    database: Engine, realm: Realm, mail_mcp: McpServer, payload: dict[str, object]
):
    zumi = ScriptedChatModel(replies=[_forward()])

    with _app(zumi)[0] as client:
        _run(client, realm, "Forward it to Ali")
        [card] = _cards(client, realm)
        early = _answer(
            client, realm, card["id"], {"type": "choose", "choice": "ALLOW_ONCE"}
        )
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        [asked] = _cards(client, realm)
        refused = _answer(client, realm, asked["id"], payload)
        statuses = _statuses(client, realm)

    assert early.status_code == 422
    assert refused.status_code == 422
    assert mail_mcp.ran == ["called ali@example.com: None"]
    assert statuses == ["waiting"]


def test_a_message_replaces_the_providers_question(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_forward(), AIMessage("Okay.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Forward it to Ali")
        [card] = _cards(client, realm)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        [asked] = _cards(client, realm)
        answered = _run(client, realm, "Wait, not yet", approval=asked["id"])
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == ["called ali@example.com: None"]
    assert _text(answered) == "Okay."
    assert statuses == ["replaced"]


def test_an_always_allowed_action_still_shows_the_providers_question_on_one_card(
    database: Engine, realm: Realm, mail_mcp: McpServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(ACTIONS, "gmail_forward", Action(can_always_allow=True))
    zumi = ScriptedChatModel(
        replies=[
            _forward(),
            AIMessage("Done."),
            _forward("mei@example.com"),
            AIMessage("Done."),
        ]
    )
    choice = {"type": "choose", "choice": "ALLOW_ONCE"}

    with _app(zumi)[0] as client:
        _run(client, realm, "Forward it to Ali")
        [card] = _cards(client, realm)
        _streamed(
            _answer(client, realm, card["id"], {"type": "approve", "always": True})
        )
        [asked] = _cards(client, realm)
        _streamed(_answer(client, realm, asked["id"], choice))
        _run(client, realm, "Forward it to Mei")
        waiting = _card(client, realm, {"to": "mei@example.com"})
        _streamed(_answer(client, realm, waiting["id"], choice))
        statuses = _statuses(client, realm)

    assert waiting["question"] == QUESTION
    assert statuses == ["allowed", "allowed"]
    assert mail_mcp.ran.count("called mei@example.com: ALLOW_ONCE") == 1
