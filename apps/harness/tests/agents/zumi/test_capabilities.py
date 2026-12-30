from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from sqlalchemy import Engine, text

from src.agents.middlewares.research_off import RESEARCH_OFF, ResearchOffMiddleware
from src.agents.sothoth.middlewares.spend_limit_middleware import SPEND_REACHED
from src.app.container.zumi import MARKETPLACE_ITEM
from src.core.config import BrowserServer
from tests.agents.zumi import test_approvals, test_async_tasks, test_zumi
from tests.agents.zumi.test_approvals import _answer, _cards, _streamed
from tests.agents.zumi.test_async_tasks import (
    RESEARCH_MAY_ANSWER,
    WRITE_PLAN,
    _decide,
    _HeldChatModel,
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
from tests.conftest import DATABASE_URL, USER, Realm, ScriptedChatModel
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
held = test_async_tasks.held

CALENDAR_TOOLS = {"google_calendar_list_events", "google_calendar_notes_find"}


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
        _RunTokenCheck(_SkillsList(server.streamable_http_app(), skills), api, found)
    ):
        _use_mcp(url, monkeypatch)
        yield found


def _prefer(client: TestClient, realm: Realm, **preferences: object) -> None:
    """Saves preferences as the user"""
    saved = client.put("/preferences", headers=realm.headers(), json=preferences)
    assert saved.status_code == 200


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
        _prefer(client, realm, capabilitiesOff=["google-calendar", "daily-plan"])
        _run(client, realm, "Hi")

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
        _prefer(client, realm, capabilitiesOff=off)
        events = _streamed(_answer(client, realm, card["id"], {"type": "approve"}))

    assert card["status"] == "waiting"
    assert marketplace.ran == ran
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == "Done."


def test_with_research_off_zumi_has_no_research_tools_and_its_prompt_claims_none(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello.")])

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        _prefer(client, realm, capabilitiesOff=["research"])
        events = _run(client, realm, "Hi")

    [offered] = zumi.offered_tools
    assert _text(events) == "Hello."
    assert offered & {"ask_research_agent", *TASK_TOOLS} == {
        "check_async_task",
        "cancel_async_task",
        "list_async_tasks",
    }
    assert "list_events" in offered
    assert "Research is switched off" in _system(zumi, 0)
    for tool in ("ask_research_agent", "start_async_task", "update_async_task"):
        assert tool not in _system(zumi, 0)


@pytest.mark.parametrize("mode", ["research", "deep_research"])
def test_a_research_mode_turn_with_research_off_ends_before_any_model_call(
    database: Engine, realm: Realm, browser: BrowserServer, mode: str
):
    uncalled = UncallableChatModel(replies=[])

    with _app(uncalled, uncalled, browser, tagger=uncalled) as client:
        _prefer(client, realm, capabilitiesOff=["research"])
        events = _run(client, realm, "Who wrote the first program?", mode=mode)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == RESEARCH_OFF
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": RESEARCH_OFF}
    ]
    assert _rows(database, "SELECT kind FROM threads") == [{"kind": "general"}]


def test_an_answer_is_not_saved_to_the_wiki_with_research_off(
    database: Engine, realm: Realm, browser: BrowserServer
):
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        asked = _run(client, realm, "Who wrote the first program?", mode="research")
        answer = next(
            e["messageId"] for e in asked if e["type"] == "TEXT_MESSAGE_START"
        )
        _prefer(client, realm, capabilitiesOff=["research"])
        saved = _run(
            client,
            realm,
            "Save to wiki",
            save={"runId": asked[0]["runId"], "messageId": answer},
        )

    assert _text(saved) == RESEARCH_OFF
    assert len(research.requests) == 1


@pytest.mark.parametrize(("kind", "subject"), [("note", "ai"), ("research", None)])
def test_a_note_or_research_thread_answers_nothing_with_research_off(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    kind: str,
    subject: str | None,
):
    uncalled = UncallableChatModel(replies=[])

    with _app(uncalled, uncalled, browser, tagger=uncalled) as client:
        _prefer(client, realm, capabilitiesOff=["research"])
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, kind, subject),
                "runId": RUN_ID,
                "messages": [{"id": "m", "role": "user", "content": "Explain this"}],
            },
        )

    events = [event for _, event in _events(response)]
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == RESEARCH_OFF


async def test_a_refresh_run_goes_on_with_research_off():
    graph = create_agent(
        ScriptedChatModel(replies=[AIMessage("Refreshed.")]),
        middleware=[ResearchOffMiddleware()],
    )

    state = await graph.ainvoke(
        {"messages": [HumanMessage("Refresh it")], "refresh": "src_0"}
    )

    assert state["messages"][-1].text == "Refreshed."


def test_a_running_task_goes_on_with_research_off_but_its_plan_does_not_start(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    research = _HeldChatModel(replies=[WRITE_PLAN])

    with _app(zumi, research, browser) as client:
        _run(client, realm, "Who wrote the first program?", mode="deep_research")
        _prefer(client, realm, capabilitiesOff=["research"])
        RESEARCH_MAY_ANSWER.set()
        _settled(client, 3)
        planned = zumi.requests[0][-1]
        started = _decide(client, realm, database, {"type": "approve"})
        _settled(client, 5)

    assert isinstance(planned, HumanMessage)
    assert "<status>waiting</status>" in planned.text
    assert _text(started) == RESEARCH_OFF
    assert started[-1]["type"] == "RUN_FINISHED"
    assert len(research.requests) == 1


@pytest.mark.parametrize(
    ("preferences", "ran"),
    [({}, ["list_events"]), ({"runLimit": 0.05}, [])],
    ids=["default", "the user's own"],
)
def test_zumi_answers_without_more_tools_once_its_run_costs_the_limit(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    preferences: dict[str, object],
    ran: list[str],
):
    zumi = ScriptedChatModel(
        replies=[
            _spending(_call("list_events", day="today"), 120_000),
            AIMessage("I stopped at your limit."),
        ]
    )

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        _prefer(client, realm, **preferences)
        events = _run(client, realm, "What is on today?")

    assert _text(events) == "I stopped at your limit."
    assert mcp.ran == ran
    if not ran:
        [refused] = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
        assert "cost limit for one run" in refused.text
        assert "cost limit of $0.05 for one run" in _system(zumi, 1)
        assert len(zumi.offered_tools) == 1


def test_one_runs_cost_counts_zumi_and_the_research_agent_once_each(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(
        replies=[
            _spending(_call("ask_research_agent", task="Who wrote it?"), 60_000),
            AIMessage("Ada Lovelace."),
        ]
    )
    research = ScriptedChatModel(
        replies=[
            _spending(_call("read_file", file_path="/a.md"), 60_000),
            _spending(_call("read_file", file_path="/b.md"), 60_000),
            AIMessage("Ada Lovelace."),
        ]
    )

    with _app(zumi, research, browser) as client:
        _prefer(client, realm, runLimit=0.07)
        _run(client, realm, "Who wrote the first program?")

    assert [
        "cost limit for one run" in _system(research, request)
        for request in range(len(research.requests))
    ] == [False, False, True]
    assert "cost limit of $0.07 for one run" in _system(zumi, 1)


@pytest.mark.parametrize(
    ("preferences", "refused"), [({}, False), ({"dailyLimit": 2.0}, True)]
)
def test_research_starts_only_under_the_users_own_daily_limit(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    preferences: dict[str, object],
    refused: bool,
):
    _spent(database, "3")
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        _prefer(client, realm, **preferences)
        events = _run(client, realm, "Who wrote the first program?", mode="research")

    assert _text(events).startswith(f"{SPEND_REACHED} of $2.00") == refused
    assert len(research.requests) == (0 if refused else 1)
