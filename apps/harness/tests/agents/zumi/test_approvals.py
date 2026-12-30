import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import anyio
import httpx
import mlflow
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel
from sqlalchemy import Engine, text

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
SHOWN_QUESTION = {key: QUESTION[key] for key in ("provider", "title", "message")}
LUNCH = {
    "id": "lunch",
    "summary": "Lunch",
    "start": {"dateTime": "2026-12-28T12:00:00+08:00", "timeZone": "Asia/Singapore"},
    "end": {"dateTime": "2026-12-28T13:00:00+08:00"},
}
EVENTS = {
    "lunch": LUNCH,
    "review": {
        **LUNCH,
        "id": "review",
        "summary": "Review",
        "recurringEventId": "reviews",
        "attendees": [
            {"email": "me@example.com", "self": True},
            {"email": "ali@example.com"},
        ],
    },
}
MESSAGES = {
    "m1": {
        "id": "m1",
        "sender": "me@example.com",
        "toRecipients": ["ali@example.com"],
        "subject": "Invoice",
        "plaintextBody": "Please pay.",
        "attachments": [{"id": "a1", "filename": "invoice.pdf"}],
        "viewUrl": "https://mail.google.com/m1",
    }
}
DRAFTS = {
    "d1": {
        "id": "d1",
        "messageId": "m2",
        "sender": "me@example.com",
        "toRecipients": ["ali@example.com"],
        "subject": "Report",
        "plaintextBody": "Here it is." + "." * 20_000,
        "viewUrl": "https://mail.google.com/d1",
    }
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
    async def gmail_reply(to: str, context: Context) -> CallToolResult:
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

    reads = ToolAnnotations(readOnlyHint=True)

    def account_data(data: dict[str, object] | None) -> CallToolResult:
        """The account's answer, as the MCP server gives it"""
        if data is None:
            return CallToolResult(
                content=[TextContent(type="text", text="Not found.")], isError=True
            )
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(data))],
            structuredContent={"provider": "google", "data": data},
        )

    @server.tool(annotations=reads)
    def google_calendar_get_event(eventId: str) -> CallToolResult:
        """Reads an event"""
        return account_data(EVENTS.get(eventId))

    @server.tool(annotations=reads)
    def google_calendar_list_calendars(pageSize: int = 100) -> CallToolResult:
        """Lists the calendars"""
        return account_data({"calendars": [{"id": "fam@group", "summary": "Family"}]})

    @server.tool(annotations=reads)
    def gmail_get_draft(draftId: str) -> CallToolResult:
        """Reads a draft"""
        return account_data(DRAFTS.get(draftId))

    @server.tool(annotations=reads)
    def gmail_get_message(messageId: str) -> CallToolResult:
        """Reads an email"""
        return account_data(MESSAGES.get(messageId))

    @server.tool(annotations=writes)
    def gmail_send_draft(draftId: str) -> str:
        """Sends a draft"""
        found.ran.append(f"sent draft {draftId}")
        return "Sent."

    @server.tool(annotations=writes)
    def gmail_forward(messageId: str, to: list[str]) -> str:
        """Forwards an email"""
        found.ran.append(f"forwarded {messageId} to {to[0]}")
        return "Forwarded."

    @server.tool(annotations=writes)
    def google_calendar_create_event(summary: str, calendarId: str) -> str:
        """Adds an event"""
        found.ran.append(f"added {summary} to {calendarId}")
        return "Added."

    @server.tool(annotations=writes)
    def google_calendar_update_event(eventId: str, startTime: str) -> str:
        """Changes an event"""
        found.ran.append(f"moved {eventId} to {startTime}")
        return "Changed."

    @server.tool(annotations=writes)
    def google_calendar_delete_event(eventId: str) -> str:
        """Deletes an event"""
        found.ran.append(f"deleted {eventId}")
        return "Deleted."

    @server.tool(annotations=reads)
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


def _verdict(asked: str) -> AIMessage:
    """The check's answer on an ordinary action"""
    return _call("Judgement", reason="It goes to Ali.", risk="medium", asked=asked)


def _app(
    zumi: ScriptedChatModel, check: ScriptedChatModel | None = None
) -> tuple[TestClient, Container]:
    """The app with Zumi on a scripted model and check judging its actions, which by
    default says the user didn't ask for any"""
    container = Container()
    container.zumi.model.override(providers.Object(zumi))
    container.zumi.check_model.override(
        providers.Object(check or ScriptedChatModel(replies=[_verdict("no")]))
    )
    return TestClient(create_app(container)), container


def _send(tool_call_id: str, **args: str) -> AIMessage:
    """Zumi's call to send an email"""
    return AIMessage(
        content="",
        tool_calls=[{"name": "gmail_send_message", "args": args, "id": tool_call_id}],
    )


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
    approvals = client.get(
        "/approvals",
        params={"thread_id": _thread(client, realm), **page},
        headers=realm.headers()
        | {
            "A2UI-Renderer-Capabilities": json.dumps(
                {"1.0": {"supportedCatalogIds": ["zumi-cards"]}}
            )
        },
    ).json()
    surfaces = [approval["card"]["createSurface"] for approval in approvals]
    return [
        {
            "id": approval["id"],
            "runId": approval["runId"],
            "threadId": approval["threadId"],
            **surface["dataModel"],
            "canAlwaysAllow": "alwaysAllow" in surface["components"][0],
        }
        for approval, surface in zip(approvals, surfaces, strict=True)
    ]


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
        [left_out] = client.get(
            "/approvals",
            params={"thread_id": card["threadId"]},
            headers=realm.headers(),
        ).json()
        ran_before = list(mail_mcp.ran)
        resumed = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))
        again = _answer(client, realm, card["id"], {"type": "approve"})
        statuses = _statuses(client, realm)

    assert asked[-1]["outcome"]["type"] == "interrupt"
    [interrupt] = asked[-1]["outcome"]["interrupts"]
    assert (interrupt["id"], interrupt["reason"], interrupt["toolCallId"]) == (
        card["id"],
        "tool_call",
        "c1",
    )
    assert {
        key: card[key] for key in card if key not in ("id", "runId", "threadId")
    } == {
        "tool": "gmail_send_message",
        "args": EMAIL,
        "target": None,
        "reason": "It goes to Ali.",
        "question": None,
        "canAlwaysAllow": True,
        "status": "waiting",
    }
    assert (left_out["id"], left_out["card"]) == (card["id"], None)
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
    ("asked", "ran", "statuses"),
    [
        ("exactly", ["sent ali@example.com: 15 min late."], ["replaced", "auto"]),
        ("no", [], ["replaced", "waiting"]),
    ],
    ids=["said_yes", "only_asked_for_a_change"],
)
def test_a_rewrite_the_user_already_said_yes_to_is_sent_without_a_second_card(
    database: Engine,
    realm: Realm,
    mail_mcp: McpServer,
    asked: str,
    ran: list[str],
    statuses: list[str],
):
    zumi = ScriptedChatModel(
        replies=[_send("c1", **EMAIL), _send("c2", **SHORT), AIMessage("Sent.")]
    )
    check = ScriptedChatModel(replies=[_verdict("no"), _verdict(asked)])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)
        _run(client, realm, "yes, make it shorter", approval=card["id"])
        cards = _cards(client, realm)

    assert mail_mcp.ran == ran
    assert [shown["status"] for shown in cards] == statuses
    assert cards[1]["args"] == SHORT
    assert [
        json.loads(line)
        for line in check.requests[1][-1].text.splitlines()
        if line.startswith('{"from"') or '"outcome"' in line
    ] == [
        {"from": "user", "text": "Email Ali I'm late"},
        {
            "action": "gmail_send_message",
            "arguments": EMAIL,
            "outcome": "not done, or unknown",
        },
        {"from": "user", "text": "yes, make it shorter"},
    ]
    assert [m.text for m in zumi.requests[1] if m.type == "human"][-1] == (
        "yes, make it shorter"
    )


def test_the_check_of_a_second_email_reads_that_the_first_was_sent(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), _send("c2", **SHORT)])
    check = ScriptedChatModel(replies=[_verdict("exactly"), _verdict("no")])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Email Ali I'm late")
        statuses = _statuses(client, realm)

    assert mail_mcp.ran == ["sent ali@example.com: Running 15 minutes late."]
    assert statuses == ["auto", "waiting"]
    assert '"outcome": "done"' in check.requests[1][-1].text


def test_a_failed_check_asks_the_user(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL)])

    with _app(zumi, ScriptedChatModel(replies=[AIMessage("yes")]))[0] as client:
        _run(client, realm, "Email Ali I'm late")
        [card] = _cards(client, realm)

    assert mail_mcp.ran == []
    assert (card["status"], card["reason"]) == ("waiting", None)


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


@pytest.mark.parametrize(
    ("mode", "ran", "card"),
    [
        ("ask", 0, ("waiting", None, False)),
        ("auto", 1, ("auto", "It goes to Ali.", False)),
        ("always_approve", 1, ("auto", None, False)),
    ],
)
def test_the_users_mode_decides_whether_an_email_they_asked_for_waits(
    database: Engine,
    realm: Realm,
    mail_mcp: McpServer,
    mode: str,
    ran: int,
    card: tuple[str, str | None, bool],
):
    zumi = ScriptedChatModel(replies=[_send("c1", **EMAIL), AIMessage("Sent.")])

    with _app(zumi, ScriptedChatModel(replies=[_verdict("exactly")]))[0] as client:
        _choose(client, realm, mode)
        _run(client, realm, "Email Ali I'm late")
        [shown] = _cards(client, realm)

    assert len(mail_mcp.ran) == ran
    assert (shown["status"], shown["reason"], shown["canAlwaysAllow"]) == card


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
        _choose(client, realm, "ask")
        _run(client, realm, "Brief me every day")
        [card] = _cards(client, realm)
        _run(client, realm, "yes", approval=card["id"])

    assert card["status"] == "waiting"
    assert mail_mcp.ran == ["scheduled Brief me at 08:00"]


def test_deleting_an_event_asks_whatever_the_user_chose(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("google_calendar_delete_event", eventId="lunch"),
            AIMessage("Deleted."),
        ]
    )

    with _app(zumi)[0] as client:
        _choose(client, realm, "always_approve")
        _run(client, realm, "Delete lunch")
        [card] = _cards(client, realm)
        always = _answer(client, realm, card["id"], {"type": "approve", "always": True})
        ran_before = list(mail_mcp.ran)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert card["canAlwaysAllow"] is False
    assert always.status_code == 422
    assert ran_before == []
    assert mail_mcp.ran == ["deleted lunch"]


def test_an_event_with_guests_is_changed_once_the_user_saw_it_as_it_was(
    database: Engine, realm: Realm, mail_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("google_calendar_update_event", eventId="review", startTime="14:00"),
            AIMessage("Moved."),
        ]
    )
    check = ScriptedChatModel(replies=[_verdict("no")])

    with _app(zumi, check)[0] as client:
        _run(client, realm, "Move the review to 2")
        [card] = _cards(client, realm)
        ran_before = list(mail_mcp.ran)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert card["target"] == {
        "summary": "Review",
        "startTime": "2026-12-28T12:00:00+08:00",
        "endTime": "2026-12-28T13:00:00+08:00",
        "allDay": False,
        "timeZone": "Asia/Singapore",
        "location": None,
        "description": None,
        "attendees": ["ali@example.com"],
        "recurrenceData": None,
        "oneOfSeries": True,
        "link": None,
    }
    assert "ali@example.com" in check.requests[0][-1].text
    assert card["canAlwaysAllow"] is True
    assert ran_before == []
    assert mail_mcp.ran == ["moved review to 14:00"]


@pytest.mark.parametrize(
    ("tool", "args", "shown", "always", "ran"),
    [
        (
            "google_calendar_delete_event",
            {"eventId": "lunch"},
            {"summary": "Lunch"},
            False,
            "deleted lunch",
        ),
        (
            "delete_schedule",
            {"id": "job-1"},
            {"task": "Morning brief", "when": "0 8 * * *"},
            True,
            "deleted job-1",
        ),
        (
            "google_calendar_create_event",
            {"summary": "Dinner", "calendarId": "fam@group"},
            {"calendar": "Family"},
            True,
            "added Dinner to fam@group",
        ),
        (
            "gmail_send_draft",
            {"draftId": "d1"},
            {
                "to": ["ali@example.com"],
                "subject": "Report",
                "body": ("Here it is." + "." * 20_000)[:20_000],
                "shortened": True,
            },
            True,
            "sent draft d1",
        ),
        (
            "gmail_forward",
            {"messageId": "m1", "to": ["mei@example.com"]},
            {
                "subject": "Invoice",
                "body": "Please pay.",
                "attachments": ["invoice.pdf"],
                "shortened": False,
            },
            True,
            "forwarded m1 to mei@example.com",
        ),
    ],
    ids=["delete", "job", "other calendar", "draft", "forward"],
)
def test_the_card_shows_what_the_action_acts_on(
    database: Engine,
    realm: Realm,
    mail_mcp: McpServer,
    tool: str,
    args: dict[str, object],
    shown: dict[str, object],
    always: bool,
    ran: str,
):
    zumi = ScriptedChatModel(replies=[_call(tool, **args), AIMessage("Done.")])

    with _app(zumi)[0] as client:
        _run(client, realm, "Do it")
        [card] = _cards(client, realm)
        ran_before = list(mail_mcp.ran)
        _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert {key: card["target"][key] for key in shown} == shown
    assert card["canAlwaysAllow"] is always
    assert ran_before == []
    assert mail_mcp.ran == [ran]


def test_the_email_a_card_shows_is_left_out_of_the_runs_traces(
    database: Engine, realm: Realm, mail_mcp: McpServer, mlflow_experiment: str
):
    asked = str(uuid4())
    zumi = ScriptedChatModel(
        replies=[_call("gmail_send_draft", draftId="d1"), AIMessage("Sent.")]
    )

    with _app(zumi)[0] as client:
        _run(client, realm, "Send my draft", asked)
        [card] = _cards(client, realm)
        events = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    mlflow.flush_trace_async_logging()
    traces = [
        trace.to_json()
        for run_id in (asked, events[0]["runId"])
        for trace in mlflow.search_traces(
            filter_string=f"trace.client_request_id = '{run_id}'", return_type="list"
        )
    ]
    assert card["target"]["body"].startswith("Here it is.")
    assert len(traces) == 2
    assert not any("Here it is." in trace for trace in traces)


@pytest.mark.parametrize("mode", ["auto", "always_approve"])
def test_an_action_on_something_that_cannot_be_read_is_not_done(
    database: Engine, realm: Realm, mail_mcp: McpServer, mode: str
):
    zumi = ScriptedChatModel(
        replies=[
            _call("google_calendar_delete_event", eventId="gone"),
            AIMessage("It's not there."),
        ]
    )

    with _app(zumi)[0] as client:
        _choose(client, realm, mode)
        _run(client, realm, "Delete lunch")
        cards = _cards(client, realm)

    assert cards == []
    assert mail_mcp.ran == []
    assert zumi.requests[-1][-1].text == (
        "This wasn't done, since what it acts on couldn't be read: "
        "<google_calendar_get_event untrusted private>\nNot found.\n"
        "</google_calendar_get_event>"
    )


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
        _choose(client, realm, "always_approve")
        _run(client, realm, "Email Ali I'm late")
        _choose(client, realm, "ask")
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
        every = _statuses(client, realm)

    assert [card["status"] for card in latest] == ["allowed", "waiting"]
    assert latest[1]["runId"] != asked["runId"]
    assert [card["status"] for card in older] == ["auto"]
    assert every == ["auto", "allowed", "waiting"]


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
    return _call("gmail_reply", to=to)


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
        "question": SHOWN_QUESTION,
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
    database: Engine, realm: Realm, mail_mcp: McpServer
):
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

    assert waiting["question"] == SHOWN_QUESTION
    assert statuses == ["allowed", "allowed"]
    assert mail_mcp.ran.count("called mei@example.com: ALLOW_ONCE") == 1
