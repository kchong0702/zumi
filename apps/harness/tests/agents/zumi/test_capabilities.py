from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastmcp import FastMCP
from fastmcp.skills.extension import SkillsExtension
from httpx import Response
from langchain_core.messages import AIMessage, HumanMessage
from mcp.types import ToolAnnotations
from sqlalchemy import Engine, text

from src.clients.mcp import MARKETPLACE_ITEM
from src.core.config import BrowserServer
from src.features.runs.usage import SPEND_REACHED
from tests.agents.zumi import test_approvals, test_zumi
from tests.agents.zumi.test_approvals import _answer, _cards, _streamed
from tests.agents.zumi.test_deep_research_tasks import (
    WRITE_PLAN,
    _approve,
    _in_process,
    _settled,
)
from tests.agents.zumi.test_installed_skills import SKILL, SkillServer, _SkillsList
from tests.agents.zumi.test_zumi import (
    TASK_TOOLS,
    HandingOverChatModel,
    McpServer,
    UncallableChatModel,
    _app,
    _call,
    _run,
    _RunTokenCheck,
    _system,
    _use_mcp,
)
from tests.clients.test_zumi_api import RUN_ID, ZumiApiStandIn, _serve
from tests.conftest import DAILY_LIMIT, DATABASE_URL, USER, Realm, ScriptedChatModel
from tests.features.conftest import _rows, _text, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

api = test_zumi.api
browser = test_zumi.browser
mcp = test_zumi.mcp

CALENDAR_TOOLS = {"google_calendar_list_events", "google_calendar_notes_find"}

RESEARCH_OFF = (
    "Research is switched off, so I can't do this. You can turn it on in Capabilities."
)


@pytest.fixture
def marketplace(
    api: ZumiApiStandIn, monkeypatch: pytest.MonkeyPatch
) -> Iterator[McpServer]:
    """An MCP server with tools of two items, one item's id starting with the other's, a
    built-in tool and two installed skills"""
    found = McpServer()
    skills = SkillServer()
    skills.skills["meeting-notes"] = SKILL.replace("daily-plan", "meeting-notes")
    server = FastMCP("mcp")
    server.add_extension(SkillsExtension())

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True),
        meta={MARKETPLACE_ITEM: "google-calendar"},
    )
    def google_calendar_list_events(day: str) -> str:
        """Lists events"""
        found.ran.append("google_calendar_list_events")
        return "Dentist"

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True),
        meta={MARKETPLACE_ITEM: "google-calendar-notes"},
    )
    def google_calendar_notes_find(text: str) -> str:
        """Finds notes"""
        return "None"

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=False),
        meta={MARKETPLACE_ITEM: "google-calendar-notes"},
    )
    def google_calendar_notes_add(text: str) -> str:
        """Adds a note"""
        found.ran.append("google_calendar_notes_add")
        return "Added."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_schedules() -> str:
        """Lists the user's jobs"""
        return "None"

    @server.resource("skill://{name}/SKILL.md")
    def skill(name: str) -> str:
        """A skill's instructions"""
        return skills.skills[name]

    for url in _serve(
        _RunTokenCheck(_SkillsList(server.http_app(), skills), api, found)
    ):
        _use_mcp(url, monkeypatch)
        yield found


def _spent(database: Engine, cost: str) -> None:
    """Records a call of the user's at cost today"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO run_tool_usage (user_id, run_id, agent, tool, provider,"
                " failed, duration_ms, cost, currency) VALUES (:user,"
                " gen_random_uuid(), 'research-agent', 'web_search', 'tavily',"
                " false, 0, :cost, 'USD')"
            ),
            {"user": USER, "cost": cost},
        )


def _spending(message: AIMessage, output_tokens: int) -> AIMessage:
    """message as a call that wrote output_tokens, at $0.50 a million"""
    return message.model_copy(
        update={
            "usage_metadata": {
                "input_tokens": 0,
                "output_tokens": output_tokens,
                "total_tokens": output_tokens,
            }
        }
    )


def test_an_items_tools_and_skill_are_gone_only_while_it_is_off(
    database: Engine, realm: Realm, browser: BrowserServer, marketplace: McpServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello.")])

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        _run(client, realm, "Hi")
        _run(client, realm, "Hi", capabilitiesOff=["google-calendar", "daily-plan"])

    before, off = zumi.offered_tools
    assert {*CALENDAR_TOOLS, "list_schedules", "read_file"} <= before
    assert before - off == {"google_calendar_list_events"}
    assert "daily-plan" in _system(zumi, 0)
    assert "daily-plan" not in _system(zumi, 1)
    assert "meeting-notes" in _system(zumi, 1)


@pytest.mark.parametrize(
    ("off", "ran"),
    [([], ["google_calendar_notes_add"]), (["google-calendar-notes"], [])],
    ids=["on", "off"],
)
def test_an_action_allowed_after_its_item_was_switched_off_does_not_run(
    database: Engine,
    realm: Realm,
    marketplace: McpServer,
    off: list[str],
    ran: list[str],
):
    zumi = ScriptedChatModel(
        replies=[
            _call("google_calendar_notes_add", text="Bring the slides"),
            AIMessage("Done."),
        ]
    )

    with test_approvals._app(zumi)[0] as client:
        _run(client, realm, "Hi")
        [card] = _cards(client, realm)
        events = _streamed(
            _answer(client, realm, card["id"], {"type": "approve"}, capabilitiesOff=off)
        )

    assert card["status"] == "waiting"
    assert marketplace.ran == ran
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == "Done."


@pytest.mark.parametrize(
    ("off", "offered"),
    [([], {"hindsight_recall"}), (["memory"], set())],
    ids=["on", "off"],
)
def test_the_research_agent_goes_without_an_items_tools_while_it_is_off(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
    off: list[str],
    offered: set[str],
):
    found = McpServer()
    server = FastMCP("mcp")

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True),
        meta={MARKETPLACE_ITEM: "memory"},
    )
    def hindsight_recall(query: str) -> str:
        """Recalls what the user's memories say about query"""
        return "Nothing."

    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("I don't know."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("I can't say.")])

    for url in _serve(_RunTokenCheck(server.http_app(), api, found)):
        _use_mcp(url, monkeypatch)
        with _app(zumi, research, browser) as client:
            _run(client, realm, "Hi", capabilitiesOff=off)

    assert research.offered_tools[0] & {"hindsight_recall"} == offered


def test_with_research_off_zumi_has_no_research_agent_and_its_prompt_claims_none(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello.")])

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        events = _run(client, realm, "Hi", capabilitiesOff=["research"])

    [offered] = zumi.offered_tools
    assert _text(events) == "Hello."
    assert offered & {"ask_research_agent", *TASK_TOOLS} == TASK_TOOLS
    assert "list_events" in offered
    assert "Research is switched off" in _system(zumi, 0)
    for tool in ("ask_research_agent", "start_async_task", "update_async_task"):
        assert tool not in _system(zumi, 0)


def _refused(response: Response) -> bool:
    """Whether the run was refused for Research being off"""
    return response.status_code == 409 and response.json()["detail"] == {
        "code": "research_off",
        "message": RESEARCH_OFF,
    }


@pytest.mark.parametrize(
    ("kind", "subject", "mode"),
    [
        ("general", None, "research"),
        ("general", None, "deep_research"),
        ("note", "ai", "normal"),
        ("research", None, "normal"),
    ],
)
def test_a_run_that_needs_research_is_refused_with_research_off(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    kind: str,
    subject: str | None,
    mode: str,
):
    uncalled = UncallableChatModel(replies=[])

    with _app(uncalled, uncalled, browser, tagger=uncalled) as client:
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, kind, subject),
                "runId": RUN_ID,
                "messages": [{"id": "m", "role": "user", "content": "Explain this"}],
                "forwardedProps": {
                    "dailyLimit": DAILY_LIMIT,
                    "mode": mode,
                    "capabilitiesOff": ["research"],
                },
            },
        )

    assert _refused(response)
    assert _rows(database, "SELECT id FROM runs") == []


def test_an_answer_is_not_saved_to_the_wiki_with_research_off(
    database: Engine, realm: Realm, browser: BrowserServer
):
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        asked = _run(client, realm, "Who wrote the first program?", mode="research")
        answer = next(
            e["messageId"] for e in asked if e["type"] == "TEXT_MESSAGE_START"
        )
        saved = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": str(uuid4()),
                "messages": [{"id": "s", "role": "user", "content": "Save to wiki"}],
                "forwardedProps": {
                    "dailyLimit": DAILY_LIMIT,
                    "save": {"runId": asked[0]["runId"], "messageId": answer},
                    "capabilitiesOff": ["research"],
                },
            },
        )

    assert _refused(saved)
    assert len(research.requests) == 1


def test_a_running_task_goes_on_with_research_off_but_its_plan_does_not_start(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = ScriptedChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _in_process(client, monkeypatch)
        _run(client, realm, "Who wrote the first program?", mode="deep_research")
        _settled(client, 3)
        planned = zumi.requests[0][-1]
        started = _approve(client, realm, database, capabilitiesOff=["research"])

    assert isinstance(planned, HumanMessage)
    assert "<status>waiting</status>" in planned.text
    assert _refused(started)
    assert len(research.requests) == 1


@pytest.mark.parametrize(
    ("kind", "subject", "props"),
    [
        ("general", None, {}),
        ("general", None, {"mode": "research"}),
        ("general", None, {"source": "schedule"}),
        ("note", "ai", {}),
        ("research", None, {}),
    ],
    ids=["general", "research mode", "schedule", "note", "research"],
)
def test_no_run_starts_once_the_users_spend_today_reached_their_daily_limit(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    kind: str,
    subject: str | None,
    props: dict[str, object],
):
    _spent(database, "2")
    uncalled = UncallableChatModel(replies=[])

    with _app(uncalled, uncalled, browser) as client:
        refused = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, kind, subject),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "What is on?"}],
                "forwardedProps": {**props, "dailyLimit": 2.0},
            },
        )

    assert refused.status_code == 402
    assert refused.json()["detail"] == (
        f"{SPEND_REACHED} of $2.00. You can raise it in Usage, or carry on after it "
        "resets."
    )
    assert _rows(database, "SELECT id FROM runs") == []


def test_at_the_daily_limit_an_action_can_be_turned_down_but_not_allowed(
    database: Engine, realm: Realm, marketplace: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("google_calendar_notes_add", text="Bring the slides"),
            AIMessage("Not added."),
        ]
    )

    with test_approvals._app(zumi)[0] as client:
        _run(client, realm, "Hi")
        [card] = _cards(client, realm)
        _spent(database, "2")
        allowed = _answer(
            client, realm, card["id"], {"type": "approve"}, dailyLimit=2.0
        )
        denied = _streamed(
            _answer(client, realm, card["id"], {"type": "reject"}, dailyLimit=2.0)
        )

    assert allowed.status_code == 402
    assert _text(denied) == "Not added."
    assert marketplace.ran == []


def test_a_run_under_the_daily_limit_may_pass_it(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    _spent(database, "4.99")
    zumi = ScriptedChatModel(
        replies=[
            _spending(_call("list_events", day="today"), 120_000),
            AIMessage("Nothing is on today."),
        ]
    )

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        events = _run(client, realm, "What is on today?")
        refused = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "And tomorrow?"}],
                "forwardedProps": {"dailyLimit": 5.0},
            },
        )

    assert _text(events) == "Nothing is on today."
    assert mcp.ran == ["list_events"]
    assert refused.status_code == 402
