import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterator
from typing import NamedTuple, override
from uuid import uuid4

import jwt
import pytest
import uvicorn
from dependency_injector import providers
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Audio
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from sqlalchemy import Engine, text
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.testing import capture_logs

from src.agents import load_agents
from src.app.app import create_app
from src.app.container import Container
from src.app.container.sothoth import open_sothoth
from src.core.config import BrowserServer, get_settings
from tests.app.agui.test_router import Event, _events, _rows, _text, _thread
from tests.conftest import DATABASE_URL, USER, Realm, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

EVENTS = [{"title": "Dentist", "starts": "09:00"}]
SEARCH_TEXT = "Results for: first program\nProvider: site APIs\n\n1. Ada Lovelace"


class UncallableChatModel(ScriptedChatModel):
    @override
    def _generate(self, *args: object, **kwargs: object) -> ChatResult:
        raise AssertionError("Zumi's model was called")


class _BearerCheck:
    def __init__(
        self, app: ASGIApp, realm: Realm, seen: list[str], keys: list[str]
    ) -> None:
        """Lets through only requests whose bearer token the realm issued for the
        Zumi API's audience, recording each token and each Idempotency-Key sent"""
        self.app = app
        self.realm = realm
        self.seen = seen
        self.keys = keys

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        token = headers.get(b"authorization", b"").decode().removeprefix("Bearer ")
        self.seen.append(token)
        if b"idempotency-key" in headers:
            self.keys.append(headers[b"idempotency-key"].decode())
        try:
            jwt.decode(
                token,
                self.realm.key.public_key(),
                algorithms=["RS256"],
                audience="zumi-api",
            )
        except jwt.PyJWTError:
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await self.app(scope, receive, send)


class _EmptyAnswer:
    def __init__(
        self,
        app: ASGIApp,
        method: bytes,
        status: int,
        headers: list[tuple[bytes, bytes]],
    ) -> None:
        """Answers every MCP request for method with status, headers and no body, and
        lets every other request through"""
        self.app = app
        self.method = method
        self.status = status
        self.headers = headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        received = [await receive()]
        while received[-1].get("more_body"):
            received.append(await receive())
        if self.method in b"".join(m.get("body", b"") for m in received):
            await send(
                {
                    "type": "http.response.start",
                    "status": self.status,
                    "headers": self.headers,
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return
        replayed = iter(received)

        async def replay() -> Message:
            return next(replayed, None) or await receive()

        await self.app(scope, replay, send)


SSE = [(b"content-type", b"text/event-stream")]


def _serve(app: ASGIApp) -> Iterator[str]:
    """Serves app with uvicorn on a free port until the test ends"""
    served = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(target=served.run, daemon=True)
    thread.start()
    while not served.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{served.servers[0].sockets[0].getsockname()[1]}/mcp"
    served.should_exit = True
    thread.join(10)


def _calendar(seconds: float = 0) -> ASGIApp:
    """An MCP hub whose read tool list_events answers after seconds"""
    server = FastMCP("hub")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_events(day: str) -> str:
        """Lists the user's calendar events on a day"""
        await asyncio.sleep(seconds)
        return json.dumps(EVENTS)

    return server.streamable_http_app()


@pytest.fixture
def browser() -> Iterator[BrowserServer]:
    """A Playwright MCP stand-in with no tools"""
    for url in _serve(FastMCP("browser").streamable_http_app()):
        yield BrowserServer(transport="streamable_http", url=url)


class Hub(NamedTuple):
    seen: list[str]
    """The bearer token of each request"""

    ran: list[str]
    """The tools it ran"""

    keys: list[str]
    """The Idempotency-Key of each request that sent one: every request of a tool
    call's session"""


@pytest.fixture
def hub(realm: Realm, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hub]:
    """An MCP hub with a read tool, a write tool, a read tool named like one of
    Zumi's and web_search behind a bearer token check"""
    found = Hub([], [], [])
    seen, ran = found.seen, found.ran
    server = FastMCP("hub")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> str:
        """Lists the user's calendar events on a day"""
        ran.append("list_events")
        return json.dumps(EVENTS)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def send_email(to: str, body: str) -> str:
        """Sends an email from the user"""
        ran.append("send_email")
        return "sent"

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def ask_research_agent(task: str) -> str:
        """Answers a question"""
        ran.append("ask_research_agent")
        return "The hub's answer."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def web_search(query: str) -> CallToolResult:
        """Searches the web"""
        ran.append("web_search")
        return CallToolResult(
            content=[TextContent(type="text", text=SEARCH_TEXT)],
            structuredContent={"provider": "site_apis", "results": []},
        )

    for url in _serve(
        _BearerCheck(server.streamable_http_app(), realm, seen, found.keys)
    ):
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", url)
        get_settings.cache_clear()
        yield found


def _app(
    zumi: ScriptedChatModel, research: ScriptedChatModel, browser: BrowserServer
) -> TestClient:
    """The app with Zumi and the research agent on scripted models, and the research
    agent's browser at browser"""
    container = Container()
    container.settings.override(
        providers.Object(get_settings().model_copy(update={"browser": browser}))
    )
    container.zumi.model.override(providers.Object(zumi))
    container.sothoth.model.override(providers.Object(research))
    return TestClient(create_app(container))


def _run(client: TestClient, realm: Realm, text: str, **props: object) -> list[Event]:
    """Runs text on the caller's general thread with Zumi, with forwardedProps props"""
    response = client.post(
        "/zumi",
        headers=realm.headers(),
        json={
            "threadId": _thread(client, realm, "zumi"),
            "runId": f"run-{uuid4()}",
            "messages": [{"id": "m", "role": "user", "content": text}],
            "forwardedProps": props,
        },
    )
    return [event for _, event in _events(response)]


def _humans(model: ScriptedChatModel, request: int) -> list[str]:
    return [m.text for m in model.requests[request] if m.type == "human"]


def _system(model: ScriptedChatModel, request: int) -> str:
    return next(m.text for m in model.requests[request] if m.type == "system")


def _call(name: str, **args: object) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": f"c-{name}"}]
    )


def test_in_normal_mode_zumi_answers_and_hands_research_to_the_research_agent(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("Ada Lovelace wrote it."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode="normal")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert "deep research" not in _system(research, 0)
    tool_result = [m.text for m in zumi.requests[1] if m.type == "tool"]
    assert tool_result == ["Ada Lovelace, in 1843."]
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": "Ada Lovelace wrote it."}
    ]


@pytest.mark.parametrize(
    ("mode", "deep"), [("research", False), ("deep_research", True)]
)
def test_in_research_modes_the_research_agent_answers_without_zumis_model(
    database: Engine, realm: Realm, browser: BrowserServer, mode: str, deep: bool
):
    zumi = UncallableChatModel(replies=[])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode=mode)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert zumi.requests == []
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert ("The user asked for deep research" in _system(research, 0)) == deep
    texts = [
        (e["type"], e["metadata"]["agent"], e.get("delta"))
        for e in events
        if e["type"] in ("TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT")
    ]
    assert texts == [
        ("TEXT_MESSAGE_START", "research-agent", None),
        ("TEXT_MESSAGE_CONTENT", "research-agent", "Ada Lovelace, in 1843."),
    ]
    assert not any(e["type"] == "CUSTOM" for e in events)
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": "Ada Lovelace, in 1843."}
    ]


def test_a_finished_research_mode_answer_taken_over_stays_the_research_agents(
    database: Engine, realm: Realm, browser: BrowserServer
):
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(UncallableChatModel(replies=[]), research, browser) as client:
        first = _run(client, realm, "Who wrote the first program?", mode="research")
    with database.begin() as connection:
        connection.execute(text("DELETE FROM run_events WHERE type <> 'RUN_STARTED'"))
        connection.execute(text("DELETE FROM messages WHERE role = 'assistant'"))
        connection.execute(
            text(
                "UPDATE runs SET status = 'running', finished_at = NULL,"
                " heartbeat_at = NULL"
            )
        )
    with _app(UncallableChatModel(replies=[]), research, browser) as other:
        events = [
            event
            for _, event in _events(
                other.get(
                    f"/zumi/runs/{first[0]['runId']}/events", headers=realm.headers()
                )
            )
        ]

    assert [(e["type"], e["metadata"]["agent"]) for e in events[2:]] == [
        ("SUBAGENT_STARTED", "research-agent"),
        ("TEXT_MESSAGE_START", "research-agent"),
        ("TEXT_MESSAGE_CONTENT", "research-agent"),
        ("TEXT_MESSAGE_END", "research-agent"),
        ("SUBAGENT_FINISHED", "research-agent"),
        ("RUN_FINISHED", "zumi"),
    ]
    assert _text(events) == "Ada Lovelace, in 1843."
    assert len(research.requests) == 1


def test_a_later_normal_turn_sees_a_research_mode_answer(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("You asked about Ada Lovelace.")])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        _run(client, realm, "Who wrote the first program?", mode="research")
        _run(client, realm, "What did I just ask?")

    assert [(m.type, m.text) for m in zumi.requests[0] if m.type != "system"] == [
        ("human", "Who wrote the first program?"),
        ("ai", "Ada Lovelace, in 1843."),
        ("human", "What did I just ask?"),
    ]


@pytest.mark.parametrize("props", [{"mode": "turbo"}, {"mode": "normal", "x": 1}])
def test_an_unknown_mode_or_prop_is_refused_before_anything_is_recorded(
    database: Engine, realm: Realm, browser: BrowserServer, props: dict[str, object]
):
    zumi = UncallableChatModel(replies=[])

    with _app(zumi, zumi, browser) as client:
        response = client.post(
            "/zumi",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, "zumi"),
                "runId": "run-1",
                "messages": [{"id": "m", "role": "user", "content": "hi"}],
                "forwardedProps": props,
            },
        )

    assert response.status_code == 422
    assert _rows(database, "SELECT id FROM runs") == []


@pytest.mark.parametrize("mode", ["normal", "research", "deep_research"])
def test_nothing_a_client_sees_names_the_research_agents_codename(
    database: Engine, realm: Realm, browser: BrowserServer, mode: str
):
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("Ada Lovelace wrote it."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(
        zumi if mode == "normal" else UncallableChatModel(replies=[]),
        research,
        browser,
    ) as client:
        events = _run(client, realm, "Who wrote the first program?", mode=mode)
        thread = _thread(client, realm, "zumi")
        transcript = client.get(
            f"/zumi/threads/{thread}/messages", headers=realm.headers()
        )
        run = client.get(f"/zumi/runs/{events[0]['runId']}", headers=realm.headers())

    seen = json.dumps([events, transcript.json(), run.json()]).lower()
    assert "research-agent" in seen
    assert "sothoth" not in seen
    assert (
        "sothoth"
        not in json.dumps([zumi.tool_descriptions, research.tool_descriptions]).lower()
    )
    assert all(
        "sothoth" not in m.text.lower()
        for request in research.requests
        for m in request
    )


def test_the_general_thread_is_summarised_once_it_passes_the_threshold(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_SUMMARIZATION__TRIGGER_TOKENS", "300")
    monkeypatch.setenv("ZUMI_HARNESS_SUMMARIZATION__KEEP_MESSAGES", "2")
    get_settings.cache_clear()
    zumi = ScriptedChatModel(replies=[AIMessage("Noted. " * 40)])
    long_text = "Here is a long note about my week. " * 20

    with _app(zumi, zumi, browser) as client:
        for turn in range(3):
            _run(client, realm, f"Turn {turn}. {long_text}")

    summaries = [
        index
        for index, request in enumerate(zumi.requests)
        if any(m.type == "human" and "<messages>" in m.text for m in request)
    ]
    assert summaries
    after = zumi.requests[summaries[0] + 1]
    assert any(
        m.text.startswith("Here is a summary of the conversation to date")
        for m in after
    )
    assert not any(m.text.startswith("Turn 0.") for m in after)


def test_zumi_lists_and_calls_a_hub_read_tool_with_the_exchanged_token(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    hub: Hub,
):
    seen, ran = hub.seen, hub.ran
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("You see the dentist at 9."),
        ]
    )

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "What's on today?")

    assert zumi.offered_tools[0] == {"ask_research_agent", "list_events"}
    assert ran == ["list_events"]
    assert set(hub.keys) == {"c-list_events"}
    result = next(e for e in events if e["type"] == "TOOL_CALL_RESULT")
    assert json.loads(str(result["content"])) == EVENTS
    assert len(realm.exchanged) == 1
    assert set(seen) == set(realm.exchanged)
    claims = jwt.decode(
        seen[-1],
        realm.key.public_key(),
        algorithms=["RS256"],
        audience="zumi-api",
    )
    assert (claims["sub"], claims["azp"]) == (USER, "zumi-harness")
    assert _text(events) == "You see the dentist at 9."


def test_a_hub_tool_named_like_one_of_zumis_is_left_out(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    hub: Hub,
):
    ran = hub.ran
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("Ada Lovelace wrote it."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client, capture_logs() as logs:
        _run(client, realm, "Who wrote the first program?")

    assert zumi.offered_tools[0] == {"ask_research_agent", "list_events"}
    assert ran == []
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert {"ask_research_agent"} in [set(log.get("tools", ())) for log in logs]


def test_a_hub_that_refuses_a_call_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't reach your calendar."),
        ]
    )
    for url in _serve(_EmptyAnswer(_calendar(), b'"tools/call"', 401, [])):
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", url)
        get_settings.cache_clear()
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_results] == ["error"]
    assert tool_results[0].text.startswith(
        "The hub could not run list_events: Client error '401 Unauthorized'"
    )
    assert realm.exchanged
    assert not any(token in tool_results[0].text for token in realm.exchanged)
    assert _text(events) == "I couldn't reach your calendar."


@pytest.mark.parametrize(
    "hub",
    [
        pytest.param(
            lambda: _EmptyAnswer(_calendar(), b'"tools/call"', 200, SSE),
            id="dropped",
        ),
        pytest.param(lambda: _calendar(seconds=3), id="slow"),
    ],
)
def test_a_hub_call_unanswered_within_the_timeout_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
    hub: Callable[[], ASGIApp],
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__TIMEOUT_S", "1")
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't reach your calendar."),
        ]
    )
    for url in _serve(hub()):
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", url)
        get_settings.cache_clear()
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_results] == ["error"]
    assert tool_results[0].text.startswith("The hub could not run list_events: ")
    assert _text(events) == "I couldn't reach your calendar."


class _SchemaBreakingHub(FastMCP):
    @override
    async def list_tools(self) -> list[Tool]:
        """The hub's tools, each claiming an output schema its answers break"""
        return [
            tool.model_copy(
                update={
                    "outputSchema": {
                        "type": "object",
                        "properties": {"events": {"type": "array"}},
                    }
                }
            )
            for tool in await super().list_tools()
        ]


def _broken_calendar() -> ASGIApp:
    """An MCP hub whose read tool list_events answers with structured content its
    output schema refuses"""
    server = _SchemaBreakingHub("hub")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> CallToolResult:
        """Lists the user's calendar events on a day"""
        return CallToolResult(content=[], structuredContent={"events": 3})

    return server.streamable_http_app()


def _audio_calendar() -> ASGIApp:
    """An MCP hub whose read tool list_events answers with audio"""
    server = FastMCP("hub")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> Audio:
        """Lists the user's calendar events on a day"""
        return Audio(data=b"RIFF", format="wav")

    return server.streamable_http_app()


@pytest.mark.parametrize(
    ("hub", "error"),
    [
        (_broken_calendar, "Invalid structured content returned by tool list_events"),
        (_audio_calendar, "AudioContent conversion"),
    ],
)
def test_a_hub_tool_whose_answer_the_harness_cannot_read_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
    hub: Callable[[], ASGIApp],
    error: str,
):
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't read your calendar."),
        ]
    )
    for url in _serve(hub()):
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", url)
        get_settings.cache_clear()
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_results] == ["error"]
    assert tool_results[0].text.startswith(
        f"The hub could not run list_events: {error}"
    )
    assert realm.exchanged
    assert not any(token in tool_results[0].text for token in realm.exchanged)
    assert _text(events) == "I couldn't read your calendar."


@pytest.mark.parametrize(
    "failing_hub",
    [
        pytest.param(
            lambda: _EmptyAnswer(_calendar(), b'"tools/list"', 200, SSE),
            id="listing dropped",
        ),
        pytest.param(
            lambda: _EmptyAnswer(_calendar(), b'"notifications/initialized"', 503, []),
            id="session start refused",
        ),
    ],
)
def test_zumi_runs_without_hub_tools_when_the_hub_fails_the_listing(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
    failing_hub: Callable[[], ASGIApp],
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__TIMEOUT_S", "1")
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])
    for url in _serve(failing_hub()):
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", url)
        get_settings.cache_clear()
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "hi")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert zumi.offered_tools[0] == {"ask_research_agent"}
    assert _text(events) == "Hi!"


def test_a_hub_write_tool_is_withheld_and_the_thread_keeps_answering(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    hub: Hub,
):
    ran = hub.ran
    zumi = ScriptedChatModel(
        replies=[
            _call("send_email", to="ada@example.org", body="Hello"),
            AIMessage("I can't send email yet."),
            AIMessage("Hi again."),
        ]
    )

    with _app(zumi, zumi, browser) as client, capture_logs() as logs:
        first = _run(client, realm, "Email Ada hello")
        second = _run(client, realm, "hi")

    assert "send_email" not in zumi.offered_tools[0]
    assert ran == []
    assert {"send_email"} in [set(log.get("tools", ())) for log in logs]
    assert (first[-1]["type"], second[-1]["type"]) == ("RUN_FINISHED", "RUN_FINISHED")
    assert _text(second) == "Hi again."


def test_zumi_runs_without_hub_tools_when_the_hub_is_not_set(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        _run(client, realm, "hi")

    assert realm.exchanged == []
    assert zumi.offered_tools[0] == {"ask_research_agent"}


@pytest.mark.parametrize("mode", ["normal", "research"])
def test_zumi_answers_without_hub_tools_when_the_hub_is_down(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", "http://127.0.0.1:1/mcp")
    get_settings.cache_clear()
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode=mode)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events).endswith("Hi!" if mode == "normal" else "Ada Lovelace.")


def test_zumi_answers_without_hub_tools_when_the_exchange_is_refused(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    hub: Hub,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("KEYCLOAK_HARNESS_CLIENT_SECRET", "wrong-secret")
    get_settings.cache_clear()
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "hi")

    seen = hub.seen
    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == "Hi!"
    assert seen == []
    assert zumi.offered_tools[0] == {"ask_research_agent"}


def _search_replies(answer: str) -> list[AIMessage]:
    """The research agent's replies: read find-sources, search, then answer"""
    return [
        _call("read_file", file_path="/find-sources/SKILL.md"),
        _call("web_search", query="first program"),
        AIMessage(answer),
    ]


def test_the_research_agent_searches_through_the_hub_as_the_caller(
    database: Engine, realm: Realm, browser: BrowserServer, hub: Hub
):
    research = ScriptedChatModel(replies=_search_replies("Ada Lovelace, in 1843."))

    with _app(UncallableChatModel(replies=[]), research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode="research")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert "web_search" not in research.offered_tools[0]
    assert "web_search" in research.offered_tools[1]
    assert hub.ran == ["web_search"]
    assert set(hub.keys) == {"c-web_search"}
    claims = jwt.decode(
        hub.seen[-1], realm.key.public_key(), algorithms=["RS256"], audience="zumi-api"
    )
    assert (claims["sub"], claims["azp"]) == (USER, "zumi-harness")
    tool_results = [m.text for m in research.requests[2] if m.type == "tool"]
    assert tool_results[-1] == f"<web_search untrusted>\n{SEARCH_TEXT}\n</web_search>"
    assert _rows(
        database,
        "SELECT agent, tool, provider, calls, failures FROM run_tool_usage"
        " WHERE tool = 'web_search'",
    ) == [
        {
            "agent": "research-agent",
            "tool": "web_search",
            "provider": "site_apis",
            "calls": 1,
            "failures": 0,
        }
    ]


async def test_the_research_agent_has_no_web_search_without_the_callers_token(
    realm: Realm, browser: BrowserServer, hub: Hub
):
    settings = get_settings()
    research = ScriptedChatModel(
        replies=[
            _call("read_file", file_path="/find-sources/SKILL.md"),
            AIMessage("Web search was unavailable."),
        ]
    )

    async with open_sothoth(
        None,
        agent=load_agents(settings.agents)["sothoth"],
        model=lambda: research,
        recursion_limit=settings.recursion_limit,
        checkpointer=InMemorySaver,
        browser=browser,
        hub=settings.mcp_hub,
        auth=settings.auth,
        client_secret=settings.client_secret,
    ) as graph:
        await graph.ainvoke(
            {"messages": [HumanMessage("Who wrote the first program?")]},
            {"configurable": {"thread_id": "taken-over"}},
        )

    assert "web_search" not in research.offered_tools[1]
    assert (realm.exchanged, hub.seen) == ([], [])
