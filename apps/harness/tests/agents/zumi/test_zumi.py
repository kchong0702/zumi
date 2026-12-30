import asyncio
import base64
import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from typing import Any, override
from uuid import UUID, uuid4

import httpx
import jwt
import mlflow
import pytest
import uvicorn
from dependency_injector import providers
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from hindsight_client import Hindsight
from hindsight_client_api.exceptions import NotFoundException
from hindsight_client_api.models.update_memory_request import UpdateMemoryRequest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Audio
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from mlflow.entities import Feedback
from pydantic import Field
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.testing import capture_logs

from src.agents import load_agents
from src.agents.memory import MemoryStore
from src.app.agui.runner import TOOLS_UNAVAILABLE
from src.app.app import create_app
from src.app.container import Container
from src.app.container import sothoth as sothoth_container
from src.app.container.sothoth import open_sothoth
from src.clients.zumi_api import RunTokenAuth, zumi_api_client
from src.core.config import BrowserServer, get_settings
from src.db import create_engine
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources.lines import source_id, text_sha256
from src.infrastructure.stores import create_pool
from tests.conftest import (
    DATABASE_URL,
    HARNESS_ACCOUNT,
    HINDSIGHT_URL,
    USER,
    Realm,
    RememberingStore,
    ScriptedChatModel,
    WaitingChatModel,
    event_stream_on,
    support_verdict,
    topic_tags,
)
from tests.features.conftest import (
    RUN_1,
    RUN_2,
    RUN_3,
    Event,
    _events,
    _rows,
    _text,
    _thread,
)
from tests.infrastructure.sources.test_refresh import OLD, PAGE, Site

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

EVENTS = [{"title": "Dentist", "starts": "09:00"}]
RUN_ID = "7d3c9a1e-2f4b-4c6d-8e0a-1b3c5d7e9f2a"
SOMEONE_ELSE = "0b5d7f9a-3c1e-4e2a-8b6d-4f8a2c6e0d3b"
REFUSAL_STATUSES = {
    "agent_access_ended": 403,
    "not_found": 404,
    "run_ended": 409,
    "keycloak_unavailable": 502,
}
UNAVAILABLE = "This run's token could not be fetched"
MCP_REFUSED = "The MCP server could not run list_events: The MCP server refused the call or failed"
SEARCH_TEXT = "Results for: first program\nProvider: public sites\n\n1. Ada Lovelace"
TASK_TOOLS = {
    "start_async_task",
    "check_async_task",
    "update_async_task",
    "cancel_async_task",
    "list_async_tasks",
}


class UncallableChatModel(ScriptedChatModel):
    @override
    def _generate(self, *args: object, **kwargs: object) -> ChatResult:
        raise AssertionError("Zumi's model was called")


class HandingOverChatModel(ScriptedChatModel):
    tool_choices: list[str | None] = Field(default_factory=list)
    handed_over: list[list[BaseMessage]] = Field(default_factory=list)

    @override
    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable:
        super().bind_tools(tools, **kwargs)
        self.tool_choices.append(kwargs.get("tool_choice"))
        return self.bind(tool_choice=kwargs.get("tool_choice"))

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        tool = kwargs.pop("tool_choice", None)
        if tool is None:
            return super()._generate(messages, stop, run_manager, **kwargs)
        self.handed_over.append(messages)
        text = next(m.text for m in reversed(messages) if m.type == "human")
        args = (
            {"task": text}
            if tool == "ask_research_agent"
            else {"description": text, "subagent_type": "research-agent"}
        )
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        "",
                        tool_calls=[{"name": tool, "args": args, "id": f"c-{uuid4()}"}],
                    ),
                    generation_info={"normalized_finish_reason": "tool_call"},
                )
            ]
        )


@dataclass
class ZumiApiStandIn:
    realm: Realm
    scope: str = "openid search browse"
    expires_in: int = 300
    runs: dict[str, str] = field(default_factory=dict)
    registered: list[tuple[str, str]] = field(default_factory=list)
    ended: set[str] = field(default_factory=set)
    issued: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    refusal: str | None = None
    registration_refused: bool = False
    registration_failures: int = 0
    uploads: dict[tuple[str, str], tuple[str, bytes] | int] = field(
        default_factory=dict
    )
    """The files users uploaded, by user and SHA-256, or the status answered in place
    of one"""

    traceparents: list[str] = field(default_factory=list)
    """The traceparent of each request that sent one"""


def _claims(realm: Realm, request: Request) -> dict[str, str] | None:
    """The claims of the request's bearer token when the realm issued it for the Zumi
    API"""
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    try:
        return jwt.decode(
            token, realm.key.public_key(), algorithms=["RS256"], audience="zumi-api"
        )
    except jwt.PyJWTError:
        return None


def _harness(realm: Realm, request: Request) -> bool:
    """Whether the request carries the harness's own token"""
    claims = _claims(realm, request)
    return claims is not None and claims["sub"] == HARNESS_ACCOUNT


def _zumi_api(api: ZumiApiStandIn) -> FastAPI:
    """A Zumi API that registers runs as their user, ends them and issues the harness
    the run tokens of a run of the user it names, as the contract in #84 says"""
    app = FastAPI()

    @app.middleware("http")
    async def keep_traceparent(
        request: Request, answer: RequestResponseEndpoint
    ) -> Response:
        api.traceparents += request.headers.getlist("traceparent")
        return await answer(request)

    @app.put("/api/runs/{run_id}")
    async def register(run_id: UUID, request: Request) -> Response:
        claims = _claims(api.realm, request)
        if claims is None:
            return Response(status_code=401)
        if api.registration_refused:
            return JSONResponse(
                {"code": "sign_in_needed", "message": "Sign in again"}, 409
            )
        if api.registration_failures:
            api.registration_failures -= 1
            return Response(status_code=503)
        if api.runs.get(str(run_id), claims["sub"]) != claims["sub"]:
            return JSONResponse({"code": "not_found", "message": "No run"}, 404)
        api.runs[str(run_id)] = claims["sub"]
        api.registered.append((str(run_id), claims["sub"]))
        return Response(status_code=204)

    @app.delete("/api/runs/{run_id}")
    async def end(run_id: UUID, request: Request) -> Response:
        if not _harness(api.realm, request):
            return Response(status_code=403)
        api.ended.add(str(run_id))
        return Response(status_code=204)

    @app.post("/api/run-tokens")
    async def run_token(request: Request) -> Response:
        if not _harness(api.realm, request):
            return Response(status_code=403)
        asked = await request.json()
        run_id = UUID(asked["runId"])
        api.asked.append(str(run_id))
        if api.refusal is not None:
            return JSONResponse(
                {"code": api.refusal, "message": "Refused"},
                REFUSAL_STATUSES[api.refusal],
            )
        if api.runs.get(str(run_id)) != asked["userId"]:
            return JSONResponse({"code": "not_found", "message": "No run"}, 404)
        if str(run_id) in api.ended:
            return JSONResponse({"code": "run_ended", "message": "Ended"}, 409)
        token = api.realm.token(
            aud=["zumi-mcp"],
            azp="zumi-app",
            sub=api.runs[str(run_id)],
            scope=api.scope,
            exp=int(time.time()) + api.expires_in,
            jti=str(uuid4()),
        )
        api.issued.append(token)
        return JSONResponse(
            {
                "accessToken": token,
                "expiresIn": api.expires_in,
                "scope": api.scope,
            }
        )

    @app.get("/api/uploads/{sha256}")
    async def upload(sha256: str, request: Request) -> Response:
        try:
            claims = jwt.decode(
                request.headers.get("authorization", "").removeprefix("Bearer "),
                api.realm.key.public_key(),
                algorithms=["RS256"],
                audience="zumi-mcp",
            )
        except jwt.PyJWTError:
            return Response(status_code=401)
        run = api.runs.get(request.headers.get("Run-Id", ""))
        if run is None or run != claims["sub"]:
            return Response(status_code=403)
        kept = api.uploads.get((claims["sub"], sha256), 404)
        if isinstance(kept, int):
            return JSONResponse({"code": "refused", "message": "No"}, kept)
        media_type, content = kept
        return Response(content, media_type=media_type)

    return app


@dataclass
class McpServer:
    seen: list[str] = field(default_factory=list)
    """The bearer token of each request"""

    run_ids: list[str] = field(default_factory=list)
    """The Run-Id of each request"""

    ran: list[str] = field(default_factory=list)
    """The tools it ran"""

    keys: list[str] = field(default_factory=list)
    """The Idempotency-Key of each request that sent one: every request of a tool
    call's session"""

    rejected: set[str] = field(default_factory=set)
    """Run tokens it answers 401, as if it no longer took them"""

    unauthorized: list[str] = field(default_factory=list)
    """The tokens it answered 401"""

    results: list[dict[str, str]] = field(default_factory=list)
    """What web_search finds"""

    traceparents: list[str] = field(default_factory=list)
    """The traceparent of each request that sent one"""


class _RunTokenCheck:
    def __init__(self, app: ASGIApp, api: ZumiApiStandIn, mcp: McpServer) -> None:
        """Lets through only requests with an unexpired run token for the MCP server and
        the Run-Id of a running run of the token's user, recording what each sent"""
        self.app = app
        self.api = api
        self.mcp = mcp

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        token = headers.get(b"authorization", b"").decode().removeprefix("Bearer ")
        run_id = headers.get(b"run-id", b"").decode()
        self.mcp.seen.append(token)
        self.mcp.run_ids.append(run_id)
        if b"traceparent" in headers:
            self.mcp.traceparents.append(headers[b"traceparent"].decode())
        if b"idempotency-key" in headers:
            self.mcp.keys.append(headers[b"idempotency-key"].decode())
        try:
            claims = jwt.decode(
                token,
                self.api.realm.key.public_key(),
                algorithms=["RS256"],
                audience="zumi-mcp",
            )
        except jwt.PyJWTError:
            claims = None
        if claims is None or token in self.mcp.rejected:
            self.mcp.unauthorized.append(token)
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        run = self.api.runs.get(run_id)
        if run is None or run_id in self.api.ended or run != claims["sub"]:
            code = "run_ended" if run_id in self.api.ended else "forbidden"
            await send({"type": "http.response.start", "status": 403, "headers": []})
            await send(
                {
                    "type": "http.response.body",
                    "body": json.dumps({"code": code, "message": "Refused"}).encode(),
                }
            )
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


def _serve(app: ASGIApp, path: str = "/mcp") -> Iterator[str]:
    """Serves app with uvicorn on a free port until the test ends, yielding the URL of
    path"""
    served = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(target=served.run, daemon=True)
    thread.start()
    while not served.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{served.servers[0].sockets[0].getsockname()[1]}{path}"
    served.should_exit = True
    thread.join(10)


def _calendar(seconds: float = 0) -> ASGIApp:
    """An MCP server whose read tool list_events answers after seconds"""
    server = FastMCP("mcp")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_events(day: str) -> str:
        """Lists the user's calendar events on a day"""
        await asyncio.sleep(seconds)
        return json.dumps(EVENTS)

    return server.streamable_http_app()


def _navigating_browser(opened: list[str]) -> ASGIApp:
    """A Playwright MCP stand-in whose browser_navigate records each URL in opened"""
    server = FastMCP("browser")

    @server.tool()
    def browser_navigate(url: str) -> str:
        """Opens url"""
        opened.append(url)
        return "Example Domain"

    return server.streamable_http_app()


@pytest.fixture
def browser() -> Iterator[BrowserServer]:
    """A Playwright MCP stand-in with no tools"""
    for url in _serve(FastMCP("browser").streamable_http_app()):
        yield BrowserServer(transport="streamable_http", url=url)


@pytest.fixture
def api(realm: Realm, monkeypatch: pytest.MonkeyPatch) -> Iterator[ZumiApiStandIn]:
    """A Zumi API stand-in, which the app's settings point at"""
    found = ZumiApiStandIn(realm)
    for url in _serve(_zumi_api(found), path=""):
        monkeypatch.setenv("ZUMI_HARNESS_MCP__API_URL", url)
        monkeypatch.setenv("ZUMI_HARNESS_ZUMI_API__REGISTER_BACKOFF_S", "0")
        get_settings.cache_clear()
        yield found


def _mcp_server(found: McpServer) -> FastMCP:
    """An MCP server with a read tool, a write tool, a read tool named like one of
    Zumi's and web_search, recording in found the tools it runs"""
    ran = found.ran
    server = FastMCP("mcp")

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True), structured_output=False
    )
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
        return "The MCP server's answer."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def web_search(query: str) -> CallToolResult:
        """Searches the web"""
        ran.append("web_search")
        return CallToolResult(
            content=[TextContent(type="text", text=SEARCH_TEXT)],
            structuredContent={"provider": "public_sites", "results": found.results},
        )

    return server


def _use_mcp(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Points the app's settings at the MCP server at url"""
    monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", url)
    get_settings.cache_clear()


@pytest.fixture
def mcp(api: ZumiApiStandIn, monkeypatch: pytest.MonkeyPatch) -> Iterator[McpServer]:
    """The MCP server of _mcp_server behind a run token check"""
    found = McpServer()
    for url in _serve(
        _RunTokenCheck(_mcp_server(found).streamable_http_app(), api, found)
    ):
        _use_mcp(url, monkeypatch)
        yield found


@pytest.fixture
def schedule_mcp(
    api: ZumiApiStandIn, monkeypatch: pytest.MonkeyPatch
) -> Iterator[McpServer]:
    """An MCP server with a tool that lists jobs and one that schedules them"""
    found = McpServer()
    server = FastMCP("mcp")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_schedules() -> str:
        """Lists the user's jobs"""
        found.ran.append("list_schedules")
        return "The user has no scheduled jobs."

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def create_schedule(task: str) -> str:
        """Schedules a job"""
        found.ran.append("create_schedule")
        return "Scheduled."

    for url in _serve(_RunTokenCheck(server.streamable_http_app(), api, found)):
        _use_mcp(url, monkeypatch)
        yield found


def _app(
    zumi: ScriptedChatModel,
    research: ScriptedChatModel,
    browser: BrowserServer,
    memory: MemoryStore | None = None,
    tagger: ScriptedChatModel | None = None,
    writer: ScriptedChatModel | None = None,
) -> TestClient:
    """The app with Zumi and the research agent on scripted models, the research
    agent's browser at browser, memory as their memory store, Hindsight's when the
    settings set one, tagger naming topics, none by default, and writer writing note
    sections"""
    container = Container()
    container.settings.override(
        providers.Object(get_settings().model_copy(update={"browser": browser}))
    )
    container.zumi.model.override(providers.Object(zumi))
    container.sothoth.model.override(providers.Object(research))
    container.sothoth.support_model.override(
        providers.Object(ScriptedChatModel(replies=[support_verdict("supported")]))
    )
    container.topic_model.override(
        providers.Object(tagger or ScriptedChatModel(replies=[topic_tags()]))
    )
    if memory is not None:
        container.memory.override(providers.Object(memory))
    if writer is not None:
        container.sothoth.writer_model.override(providers.Object(writer))
    return TestClient(create_app(container))


def _run(
    client: TestClient,
    realm: Realm,
    text: str,
    run_id: str | None = None,
    **props: object,
) -> list[Event]:
    """Runs text on the caller's general thread with Zumi as run_id, a new run by
    default, with forwardedProps props"""
    response = client.post(
        "/runs",
        headers=realm.headers(),
        json={
            "threadId": _thread(client, realm),
            "runId": run_id or str(uuid4()),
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
    zumi = HandingOverChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("Ada Lovelace wrote it."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode="normal")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert zumi.tool_choices == [None, None]
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert "deep research" not in _system(research, 0)
    tool_result = [m.text for m in zumi.requests[1] if m.type == "tool"]
    assert tool_result == ["Ada Lovelace, in 1843."]
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": "Ada Lovelace wrote it."}
    ]


def test_in_research_mode_zumi_must_hand_the_message_to_the_research_agent_whose_answer_ends_the_turn(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode="research")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert zumi.tool_choices == ["ask_research_agent"]
    assert [
        (e["type"], e.get("toolCallName") or e.get("content"))
        for e in events
        if e["type"].startswith("TOOL_CALL")
    ] == [
        ("TOOL_CALL_START", "ask_research_agent"),
        ("TOOL_CALL_END", None),
        ("TOOL_CALL_RESULT", "The research agent answered the user."),
    ]
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert "The user asked for deep research" not in _system(research, 0)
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


def test_zumi_and_the_research_agent_both_see_a_picture_the_user_attached(
    database: Engine,
    realm: Realm,
    api: ZumiApiStandIn,
    mcp: McpServer,
    browser: BrowserServer,
):
    picture = b"\x89PNG a cat"
    sha256 = hashlib.sha256(picture).hexdigest()
    api.uploads[USER, sha256] = ("image/png", picture)
    link = f"![cat.png](asset:{sha256})"
    zumi = HandingOverChatModel(
        replies=[
            _call("ask_research_agent", task=f"Which breed is this cat? {link}"),
            AIMessage("A Bengal."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("A Bengal.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, f"Which breed?\n\n{link}")

    assert events[-1]["type"] == "RUN_FINISHED"
    shown = {
        "type": "image",
        "base64": base64.b64encode(picture).decode(),
        "mime_type": "image/png",
    }
    for asked in (zumi.requests[0], zumi.requests[1], research.requests[0]):
        [message] = [message for message in asked if message.type == "human"]
        assert message.content[1] == shown
    assert _rows(database, "SELECT content FROM messages WHERE role = 'user'") == [
        {"content": f"Which breed?\n\n{link}"}
    ]


@pytest.mark.parametrize(
    ("thread", "agent"),
    [(("note", "computing"), "sothoth"), (("general",), "research-agent")],
)
def test_the_client_gets_only_the_research_agents_answer_that_passed_its_checks(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    thread: tuple[str, ...],
    agent: str,
):
    draft = "Ada Lovelace wrote it [src_000000000000:1]."
    research = ScriptedChatModel(
        replies=[AIMessage(draft), AIMessage("Ada Lovelace, in 1843.")]
    )

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, *thread),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Who?"}],
                "forwardedProps": {"mode": "research"},
            },
        )
        events = [event for _, event in _events(response)]

    told = research.requests[1][-1]
    assert isinstance(told, HumanMessage)
    assert "src_000000000000 wasn't read with fetch_source in this turn" in told.text
    assert [
        (e["type"], e["metadata"]["agent"], e.get("delta"))
        for e in events
        if e["type"].startswith("TEXT_MESSAGE")
    ] == [
        (
            "TEXT_MESSAGE_START",
            agent,
            None,
        ),
        (
            "TEXT_MESSAGE_CONTENT",
            agent,
            "Ada Lovelace, in 1843.",
        ),
        ("TEXT_MESSAGE_END", agent, None),
    ]
    assert not any(draft in json.dumps(e) for e in events)
    assert not any(e["type"] == "CUSTOM" for e in events)
    assert _rows(database, "SELECT content FROM messages WHERE role = 'assistant'") == [
        {"content": "Ada Lovelace, in 1843."}
    ]


def test_a_runs_end_marks_cited_the_reads_its_answer_cites(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        sothoth_container, "PublicTransport", lambda: httpx.MockTransport(Site(OLD))
    )
    pods = source_id(text_sha256("A pod runs containers.\nIt shares a network."))
    research = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "fetch_source",
                        "args": {"url": PAGE},
                        "id": "c-fetch",
                    }
                ],
            ),
            AIMessage(f"A pod runs containers [{pods}:1]."),
        ]
    )

    with _app(UncallableChatModel(replies=[]), research, browser) as client:
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, "note", "computing"),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Pods?"}],
            },
        )
        events = [event for _, event in _events(response)]

    assert not any(e["type"] == "CUSTOM" for e in events)
    assert _rows(
        database,
        "SELECT snapshot_id, cited FROM research_reads "
        "JOIN research_source_versions USING (source_id, version)",
    ) == [{"snapshot_id": pods, "cited": True}]


def test_the_research_agents_reasoning_and_tool_calls_stream_before_its_answer(
    database: Engine, realm: Realm, browser: BrowserServer
):
    research = ScriptedChatModel(
        replies=[
            AIMessage(
                content=[{"type": "reasoning", "reasoning": "Read the skill first."}],
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"file_path": "/find-sources/SKILL.md"},
                        "id": "c-read",
                    }
                ],
            ),
            AIMessage("Ada Lovelace, in 1843."),
        ]
    )

    with _app(UncallableChatModel(replies=[]), research, browser) as client:
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, "note", "computing"),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Who?"}],
            },
        )
        events = [event for _, event in _events(response)]

    assert [
        (e["type"], e.get("delta") or e.get("toolCallName"))
        for e in events
        if not e["type"].startswith(("STEP_", "RUN_"))
    ] == [
        ("REASONING_START", None),
        ("REASONING_MESSAGE_START", None),
        ("REASONING_MESSAGE_CONTENT", "Read the skill first."),
        ("REASONING_MESSAGE_END", None),
        ("REASONING_END", None),
        ("TOOL_CALL_START", "read_file"),
        ("TOOL_CALL_ARGS", '{"file_path": "/find-sources/SKILL.md"}'),
        ("TOOL_CALL_END", None),
        ("TOOL_CALL_RESULT", None),
        ("TEXT_MESSAGE_START", None),
        ("TEXT_MESSAGE_CONTENT", "Ada Lovelace, in 1843."),
        ("TEXT_MESSAGE_END", None),
    ]


def test_a_finished_research_mode_answer_taken_over_stays_the_research_agents(
    database: Engine, realm: Realm, browser: BrowserServer
):
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        first = _run(client, realm, "Who wrote the first program?", mode="research")
    with database.begin() as connection:
        connection.execute(text("DELETE FROM run_events WHERE type <> 'RUN_STARTED'"))
        connection.execute(text("DELETE FROM messages WHERE role = 'assistant'"))
        connection.execute(
            text("UPDATE runs SET status = 'running', finished_at = NULL")
        )
    with _app(UncallableChatModel(replies=[]), research, browser) as other:
        events = [
            event
            for _, event in _events(
                other.get(f"/runs/{first[0]['runId']}/events", headers=realm.headers())
            )
        ]

    assert [(e["type"], e["metadata"]["agent"]) for e in events[2:]] == [
        ("STATE_SNAPSHOT", "zumi"),
        ("SUBAGENT_STARTED", "research-agent"),
        ("TEXT_MESSAGE_START", "research-agent"),
        ("TEXT_MESSAGE_CONTENT", "research-agent"),
        ("TEXT_MESSAGE_END", "research-agent"),
        ("SUBAGENT_FINISHED", "research-agent"),
        ("RUN_FINISHED", "zumi"),
    ]
    assert _text(events) == "Ada Lovelace, in 1843."
    assert [e["messageId"] for e in events if e["type"] == "TEXT_MESSAGE_START"] == [
        e["messageId"] for e in first if e["type"] == "TEXT_MESSAGE_START"
    ]
    assert len(research.requests) == 1


def test_a_later_normal_turn_sees_a_research_mode_answer(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[AIMessage("You asked about Ada Lovelace.")])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client:
        _run(client, realm, "Who wrote the first program?", mode="research")
        _run(client, realm, "What did I just ask?")

    assert [(m.type, m.text) for m in zumi.requests[0] if m.type != "system"] == [
        ("human", "Who wrote the first program?"),
        ("ai", ""),
        ("tool", "The research agent answered the user."),
        ("ai", "Ada Lovelace, in 1843."),
        ("human", "What did I just ask?"),
    ]


@pytest.mark.parametrize(
    "props", [{"mode": "turbo"}, {"mode": "normal", "x": 1}, {"subject": "argocd"}]
)
def test_an_unknown_mode_or_prop_is_refused_before_anything_is_recorded(
    database: Engine, realm: Realm, browser: BrowserServer, props: dict[str, object]
):
    zumi = UncallableChatModel(replies=[])

    with _app(zumi, zumi, browser) as client:
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": RUN_ID,
                "messages": [{"id": "m", "role": "user", "content": "hi"}],
                "forwardedProps": props,
            },
        )

    assert response.status_code == 422
    assert _rows(database, "SELECT id FROM runs") == []


@pytest.mark.parametrize("mode", ["normal", "research"])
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
        zumi if mode == "normal" else HandingOverChatModel(replies=[]),
        research,
        browser,
    ) as client:
        events = _run(client, realm, "Who wrote the first program?", mode=mode)
        thread = _thread(client, realm)
        transcript = client.get(f"/threads/{thread}/messages", headers=realm.headers())
        run = client.get(f"/runs/{events[0]['runId']}", headers=realm.headers())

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


def test_zumi_registers_its_run_calls_the_mcp_server_with_the_run_token_and_ends_the_run(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("You see the dentist at 9."),
        ]
    )

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "What's on today?")

    run_id = str(events[0]["runId"])
    assert api.registered == [(run_id, USER)]
    assert zumi.offered_tools[0] == {
        "ask_research_agent",
        *TASK_TOOLS,
        "list_events",
        "send_email",
    }
    assert mcp.ran == ["list_events"]
    assert set(mcp.keys) == {"c-list_events"}
    result = next(e for e in events if e["type"] == "TOOL_CALL_RESULT")
    assert result["content"] == (
        f"<list_events untrusted private>\n{json.dumps(EVENTS)}\n</list_events>"
    )
    assert api.issued == [mcp.seen[0]]
    assert set(mcp.seen) == set(api.issued)
    assert set(mcp.run_ids) == {run_id}
    claims = jwt.decode(
        mcp.seen[-1],
        realm.key.public_key(),
        algorithms=["RS256"],
        audience="zumi-mcp",
    )
    assert (claims["sub"], claims["scope"]) == (USER, "openid search browse")
    assert _text(events) == "You see the dentist at 9."
    assert api.ended == {run_id}


def test_the_research_agent_cannot_use_the_users_accounts_in_zumis_run(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="What do my events say?"),
            AIMessage("It can't see them."),
        ]
    )
    research = ScriptedChatModel(
        replies=[_call("list_events", day="today"), AIMessage("I can't read events.")]
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, "Research my events")

    assert "list_events" in zumi.offered_tools[0]
    assert not any("list_events" in offered for offered in research.offered_tools)
    assert mcp.ran == []


def test_an_mcp_tool_named_like_one_of_zumis_is_left_out(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
):
    ran = mcp.ran
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            AIMessage("Ada Lovelace wrote it."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(zumi, research, browser) as client, capture_logs() as logs:
        _run(client, realm, "Who wrote the first program?")

    assert zumi.offered_tools[0] == {
        "ask_research_agent",
        *TASK_TOOLS,
        "list_events",
        "send_email",
    }
    assert ran == []
    assert _humans(research, 0) == ["Who wrote the first program?"]
    assert {"ask_research_agent"} in [set(log.get("tools", ())) for log in logs]


def test_an_mcp_server_that_refuses_a_call_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
):
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't reach your calendar."),
        ]
    )
    for url in _serve(_EmptyAnswer(_calendar(), b'"tools/call"', 401, [])):
        _use_mcp(url, monkeypatch)
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [(m.status, m.text) for m in tool_results] == [("error", MCP_REFUSED)]
    assert len(api.issued) == 2
    assert _text(events) == "I couldn't reach your calendar."


@pytest.mark.parametrize(
    "mcp",
    [
        pytest.param(
            lambda: _EmptyAnswer(_calendar(), b'"tools/call"', 200, SSE),
            id="dropped",
        ),
        pytest.param(lambda: _calendar(seconds=3), id="slow"),
    ],
)
def test_an_mcp_call_unanswered_within_the_timeout_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
    mcp: Callable[[], ASGIApp],
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP__TIMEOUT_S", "1")
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't reach your calendar."),
        ]
    )
    for url in _serve(mcp()):
        _use_mcp(url, monkeypatch)
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_results] == ["error"]
    assert tool_results[0].text.startswith("The MCP server could not run list_events: ")
    assert _text(events) == "I couldn't reach your calendar."


class _SchemaBreakingServer(FastMCP):
    @override
    async def list_tools(self) -> list[Tool]:
        """The MCP server's tools, each claiming an output schema its answers break"""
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
    """An MCP server whose read tool list_events answers with structured content its
    output schema refuses"""
    server = _SchemaBreakingServer("mcp")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> CallToolResult:
        """Lists the user's calendar events on a day"""
        return CallToolResult(content=[], structuredContent={"events": 3})

    return server.streamable_http_app()


def _audio_calendar() -> ASGIApp:
    """An MCP server whose read tool list_events answers with audio"""
    server = FastMCP("mcp")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> Audio:
        """Lists the user's calendar events on a day"""
        return Audio(data=b"RIFF", format="wav")

    return server.streamable_http_app()


@pytest.mark.parametrize(
    ("mcp", "error"),
    [
        (_broken_calendar, "Invalid structured content returned by tool list_events"),
        (_audio_calendar, "AudioContent conversion"),
    ],
)
def test_an_mcp_tool_whose_answer_the_harness_cannot_read_fails_only_that_call(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
    mcp: Callable[[], ASGIApp],
    error: str,
):
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("I couldn't read your calendar."),
        ]
    )
    for url in _serve(mcp()):
        _use_mcp(url, monkeypatch)
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [m.status for m in tool_results] == ["error"]
    assert tool_results[0].text.startswith(
        f"The MCP server could not run list_events: {error}"
    )
    assert api.issued
    assert not any(token in tool_results[0].text for token in api.issued)
    assert _text(events) == "I couldn't read your calendar."


@pytest.mark.parametrize(
    "failing_mcp",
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
def test_zumi_runs_without_mcp_tools_when_the_mcp_server_fails_the_listing(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
    failing_mcp: Callable[[], ASGIApp],
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP__TIMEOUT_S", "1")
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])
    for url in _serve(failing_mcp()):
        _use_mcp(url, monkeypatch)
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "hi")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert zumi.offered_tools[0] == {"ask_research_agent", *TASK_TOOLS}
    assert _text(events) == "Hi!"


def test_an_mcp_write_tool_waits_for_the_user_and_the_thread_keeps_answering(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
):
    ran = mcp.ran
    zumi = ScriptedChatModel(
        replies=[
            _call("send_email", to="ada@example.org", body="Hello"),
            AIMessage("Hi again."),
        ]
    )

    with _app(zumi, zumi, browser) as client:
        first = _run(client, realm, "Email Ada hello")
        second = _run(client, realm, "hi")

    assert ran == []
    assert first[-1]["outcome"]["type"] == "interrupt"
    assert second[-1]["type"] == "RUN_FINISHED"
    assert _text(second) == "Hi again."


def test_zumi_runs_without_mcp_tools_when_the_mcp_server_is_not_set(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        _run(client, realm, "hi")

    assert (realm.exchanged, realm.signed_in) == ([], [])
    assert zumi.offered_tools[0] == {"ask_research_agent", *TASK_TOOLS}


@pytest.mark.parametrize("mode", ["normal", "research"])
def test_zumi_answers_without_mcp_tools_when_the_mcp_server_is_down(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
):
    _use_mcp("http://127.0.0.1:1/mcp", monkeypatch)
    zumi = HandingOverChatModel(replies=[AIMessage("Hi!")])
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace.")])

    with _app(zumi, research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode=mode)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events).endswith("Hi!" if mode == "normal" else "Ada Lovelace.")


def _ends_as_tools_unavailable(events: list[Event], database: Engine) -> None:
    """Checks the run ended as tools_unavailable before its agent ran, with the fixed
    message kept in its history"""
    assert [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert (events[-1]["code"], events[-1]["message"]) == (
        "tools_unavailable",
        TOOLS_UNAVAILABLE,
    )
    assert _rows(database, "SELECT status, error_code FROM runs") == [
        {"status": "error", "error_code": "tools_unavailable"}
    ]


def test_a_run_whose_exchange_is_refused_ends_as_tools_unavailable(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("KEYCLOAK_HARNESS_CLIENT_SECRET", "wrong-secret")
    get_settings.cache_clear()
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "hi")

    _ends_as_tools_unavailable(events, database)
    assert (api.registered, mcp.seen, zumi.requests) == ([], [], [])


def test_a_run_the_zumi_api_refuses_ends_as_tools_unavailable_without_another_try(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    api.registration_refused = True
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client, capture_logs() as logs:
        events = _run(client, realm, "hi")

    _ends_as_tools_unavailable(events, database)
    assert (api.issued, mcp.seen, zumi.requests) == ([], [], [])
    assert [
        log["attempt"] for log in logs if log["event"] == ("registering the run failed")
    ] == [1]
    assert api.ended == set()


def test_a_run_and_what_it_calls_are_in_the_trace_of_the_request_that_sent_it(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    trace = uuid4().hex
    zumi = ScriptedChatModel(
        replies=[_call("list_events", day="today"), AIMessage("The dentist at 9.")]
    )

    with _app(zumi, zumi, browser) as client:
        client.headers["traceparent"] = f"00-{trace}-00f067aa0ba902b7-01"
        _run(client, realm, "What's on today?")

    assert len(api.traceparents) == len(api.registered + api.asked) + len(api.ended)
    assert len(mcp.traceparents) == len(mcp.seen)
    assert {sent.split("-")[1] for sent in api.traceparents + mcp.traceparents} == {
        trace
    }


def test_a_run_taken_over_stays_in_the_trace_of_the_request_that_sent_it(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    trace = uuid4().hex
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!"), AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        client.headers["traceparent"] = f"00-{trace}-00f067aa0ba902b7-01"
        _run(client, realm, "hi", RUN_ID)
    with database.begin() as connection:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            connection.execute(text(f"DELETE FROM {table}"))
        connection.execute(text("DELETE FROM run_events WHERE type <> 'RUN_STARTED'"))
        connection.execute(text("DELETE FROM messages WHERE role = 'assistant'"))
        connection.execute(
            text("UPDATE runs SET status = 'running', finished_at = NULL")
        )
    api.traceparents.clear()
    with _app(zumi, zumi, browser) as other:
        events = _events(other.get(f"/runs/{RUN_ID}/events", headers=realm.headers()))

    assert any(event.get("name") == "run_resumed" for _, event in events)
    assert {sent.split("-")[1] for sent in api.traceparents} == {trace}


def test_a_registration_that_fails_once_is_tried_again(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    api.registration_failures = 1
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "hi")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert _text(events) == "Hi!"
    assert [run for run, _ in api.registered] == [events[0]["runId"]]


def _search_replies(answer: str) -> list[AIMessage]:
    """The research agent's replies: read find-sources, search, then answer"""
    return [
        _call("read_file", file_path="/find-sources/SKILL.md"),
        _call("web_search", query="first program"),
        AIMessage(answer),
    ]


def test_the_research_agent_searches_through_the_mcp_server_as_the_caller(
    database: Engine, realm: Realm, browser: BrowserServer, mcp: McpServer
):
    research = ScriptedChatModel(replies=_search_replies("Ada Lovelace, in 1843."))

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        events = _run(client, realm, "Who wrote the first program?", mode="research")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert "web_search" not in research.offered_tools[0]
    assert "web_search" in research.offered_tools[1]
    assert mcp.ran == ["web_search"]
    assert set(mcp.keys) == {"c-web_search"}
    claims = jwt.decode(
        mcp.seen[-1], realm.key.public_key(), algorithms=["RS256"], audience="zumi-mcp"
    )
    assert claims["sub"] == USER
    assert set(mcp.run_ids) == {events[0]["runId"]}
    tool_results = [m.text for m in research.requests[2] if m.type == "tool"]
    assert tool_results[-1] == f"<web_search untrusted>\n{SEARCH_TEXT}\n</web_search>"
    assert _rows(
        database,
        "SELECT agent, tool, provider, failed, cost FROM run_tool_usage"
        " WHERE tool = 'web_search'",
    ) == [
        {
            "agent": "research-agent",
            "tool": "web_search",
            "provider": "public_sites",
            "failed": False,
            "cost": 0,
        }
    ]


class _ActingChatModel(ScriptedChatModel):
    act: Callable[[], None]

    @override
    def _generate(self, *args: object, **kwargs: object) -> ChatResult:
        self.act()
        return super()._generate(*args, **kwargs)


def _list_events(call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "list_events", "args": {"day": "today"}, "id": call_id}],
    )


def test_a_run_outliving_its_first_run_token_keeps_calling_the_mcp_server(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    monkeypatch: pytest.MonkeyPatch,
):
    api.expires_in = 2
    monkeypatch.setenv("ZUMI_HARNESS_MCP__RENEW_BEFORE_S", "1")
    found = McpServer()
    zumi = ScriptedChatModel(
        replies=[
            _list_events("c-0"),
            _list_events("c-9"),
            AIMessage("You see the dentist at 9."),
        ]
    )
    for url in _serve(_RunTokenCheck(_calendar(seconds=1.3), api, found)):
        _use_mcp(url, monkeypatch)
        with _app(zumi, zumi, browser) as client:
            events = _run(client, realm, "What's on today?")

    first_expiry = jwt.decode(api.issued[0], options={"verify_signature": False})["exp"]
    assert time.time() > first_expiry
    assert len(api.issued) >= 2
    assert found.unauthorized == []
    tool_results = [
        m for request in zumi.requests for m in request if isinstance(m, ToolMessage)
    ]
    assert {m.tool_call_id: m.status for m in tool_results} == {
        "c-0": "success",
        "c-9": "success",
    }
    assert _text(events) == "You see the dentist at 9."


def test_an_mcp_server_that_no_longer_takes_the_run_token_gets_a_new_one_once(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = _ActingChatModel(
        replies=[_call("list_events", day="today"), AIMessage("Dentist at 9.")],
        act=lambda: mcp.rejected.update(api.issued),
    )

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "What's on today?")

    assert mcp.ran == ["list_events"]
    assert mcp.unauthorized == [api.issued[0]]
    assert len(api.issued) == 2
    assert _text(events) == "Dentist at 9."


@pytest.mark.parametrize(
    ("refusal", "reason"),
    [
        ("agent_access_ended", "Agents may no longer act for this user"),
        ("run_ended", "This run may no longer act for the user"),
        ("keycloak_unavailable", UNAVAILABLE),
    ],
)
def test_a_run_whose_access_ended_gets_the_reason_as_the_mcp_tools_error(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
    refusal: str,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_MCP__RENEW_BEFORE_S", str(api.expires_in))
    zumi = _ActingChatModel(
        replies=[_call("list_events", day="today"), AIMessage("I can't, sorry.")],
        act=lambda: setattr(api, "refusal", refusal),
    )

    with _app(zumi, zumi, browser) as client:
        events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert mcp.ran == []
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [(m.status, m.text) for m in tool_results] == [
        ("error", f"The MCP server could not run list_events: {reason}")
    ]


def test_an_mcp_server_that_refuses_an_ended_run_tells_the_model_only_a_fixed_reason(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = _ActingChatModel(
        replies=[_call("list_events", day="today"), AIMessage("I can't, sorry.")],
        act=lambda: api.ended.update(api.runs),
    )

    with _app(zumi, zumi, browser) as client, capture_logs() as logs:
        events = _run(client, realm, "What's on today?")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert mcp.ran == []
    tool_results = [m for m in zumi.requests[1] if isinstance(m, ToolMessage)]
    assert [(m.status, m.text) for m in tool_results] == [("error", MCP_REFUSED)]
    assert "the MCP server failed a tool call" in [log["event"] for log in logs]


def test_a_run_taken_over_without_the_callers_token_still_calls_the_mcp_server(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    with _app(
        ScriptedChatModel(replies=[AIMessage("Hi!")]),
        UncallableChatModel(replies=[]),
        browser,
    ) as client:
        run_id = str(_run(client, realm, "What's on today?")[0]["runId"])
    with database.begin() as connection:
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            connection.execute(text(f"DELETE FROM {table}"))
        connection.execute(text("DELETE FROM run_events WHERE type <> 'RUN_STARTED'"))
        connection.execute(text("DELETE FROM messages WHERE role = 'assistant'"))
        connection.execute(
            text("UPDATE runs SET status = 'running', finished_at = NULL")
        )
    api.ended.clear()
    zumi = ScriptedChatModel(
        replies=[_call("list_events", day="today"), AIMessage("Dentist at 9.")]
    )

    with _app(zumi, UncallableChatModel(replies=[]), browser) as other:
        events = [
            event
            for _, event in _events(
                other.get(f"/runs/{run_id}/events", headers=realm.headers())
            )
        ]

    assert [e["type"] for e in events][-1] == "RUN_FINISHED"
    assert any(e.get("name") == "run_resumed" for e in events)
    assert zumi.offered_tools[0] == {
        "ask_research_agent",
        *TASK_TOOLS,
        "list_events",
        "send_email",
    }
    assert mcp.ran == ["list_events"]
    assert set(mcp.run_ids) == {run_id}
    assert api.registered == [(run_id, USER)]
    assert _text(events) == "Dentist at 9."
    assert api.ended == {run_id}


@pytest.mark.parametrize(
    ("scope", "refusal", "error"),
    [
        ("openid search browse", None, None),
        (
            "openid search",
            None,
            "This run may not use browser_navigate: its token doesn't grant browse",
        ),
        (
            "openid search browse",
            "agent_access_ended",
            (
                "This run may not use browser_navigate: Agents may no longer act for"
                " this user"
            ),
        ),
        *(
            (
                "openid search browse",
                failure,
                f"This run may not use browser_navigate: {UNAVAILABLE}",
            )
            for failure in ("not_found", "keycloak_unavailable", "unreachable")
        ),
    ],
)
async def test_the_research_agent_browses_only_while_the_run_token_grants_browse(
    database: Engine,
    api: ZumiApiStandIn,
    mcp: McpServer,
    scope: str,
    refusal: str | None,
    error: str | None,
):
    settings = get_settings()
    opened: list[str] = []
    api.scope = scope
    api.refusal = None if refusal == "unreachable" else refusal
    api.runs[RUN_ID] = USER
    mcp_settings = settings.mcp
    if refusal == "unreachable":
        mcp_settings = mcp_settings.model_copy(update={"api_url": "http://127.0.0.1:9"})
    zumi_api = zumi_api_client(
        mcp_settings, settings.zumi_api, settings.auth, settings.client_secret
    )
    assert zumi_api is not None
    research = ScriptedChatModel(
        replies=[
            _call("browser_navigate", url="https://example.org"),
            AIMessage("Done."),
        ]
    )

    for url in _serve(_navigating_browser(opened)):
        async with open_sothoth(
            UUID(RUN_ID),
            RunTokenAuth(zumi_api, UUID(RUN_ID), UUID(USER), registered=True),
            UUID(USER),
            agent=load_agents(settings.agents)["sothoth"],
            model=lambda: research,
            recursion_limit=settings.recursion_limit,
            checkpointer=InMemorySaver,
            browser=BrowserServer(transport="streamable_http", url=url),
            mcp=settings.mcp,
            wiki=settings.wiki,
            merge_model=lambda: research,
            sessions=async_sessionmaker(create_engine(settings.database)),
            event_stream=event_stream_on(
                async_sessionmaker(create_engine(settings.database))
            ),
            sources=settings.sources,
            sandbox=settings.sandbox,
            e2b_api_key=None,
            gate=settings.completion_gate,
            crossref=settings.crossref,
            grader=None,
            grader_model=lambda: ScriptedChatModel(replies=[]),
            deep_research=settings.deep_research,
            quick_research=settings.quick_research,
            spend=settings.spend,
            note_model=lambda: pytest.fail("no page is noted"),
            writer_model=lambda: pytest.fail("no section is written"),
            support_model=lambda: ScriptedChatModel(
                replies=[support_verdict("supported")]
            ),
            memory=None,
            learner_store=InMemoryStore,
            topic_model=lambda: ScriptedChatModel(replies=[topic_tags()]),
            learner=settings.learner,
            mark_model=lambda: ScriptedChatModel(replies=[]),
            quiz=settings.quiz,
            experiments=settings.experiments,
            slots=ExperimentSlots(settings.experiments),
            drawer=load_agents(settings.agents)["drawer"],
            drawer_model=lambda: research,
            diagrams=settings.diagrams,
            pictures=settings.pictures,
            visuals=settings.visuals,
            maths=settings.maths,
            refresh=settings.source_refresh,
        ) as graph:
            await graph.ainvoke(
                {"messages": [HumanMessage("Open example.org")]},
                {"configurable": {"thread_id": "browse"}},
            )

    result = next(m for m in research.requests[1] if isinstance(m, ToolMessage))
    if error is None:
        assert opened == ["https://example.org"]
        assert result.status == "success"
    else:
        assert opened == []
        assert (result.status, result.text) == ("error", error)


async def test_the_researcher_records_search_results_and_browses_only_with_browse(
    database: Engine, run_id: UUID, api: ZumiApiStandIn, mcp: McpServer
):
    settings = get_settings()
    opened: list[str] = []
    api.scope = "openid search"
    api.runs[str(run_id)] = USER
    mcp.results.append(
        {"title": "Pods", "url": "https://example.org/pods", "text": "A pod runs."}
    )
    zumi_api = zumi_api_client(
        settings.mcp, settings.zumi_api, settings.auth, settings.client_secret
    )
    assert zumi_api is not None
    research = ScriptedChatModel(
        replies=[
            _call(
                "write_research_plan",
                sub_questions=["What does a pod run?"],
                note="k8s/pods.md",
            ),
            _call("task", description="Find pods", subagent_type="researcher"),
            _call("read_file", file_path="/find-sources/SKILL.md"),
            _call("web_search", query="pods"),
            _call("browser_navigate", url="https://example.org"),
            _call("Findings", findings=[]),
            _call("mark_sub_question", number=1, status="not_found"),
            AIMessage("Done."),
        ]
    )
    config: RunnableConfig = {"configurable": {"thread_id": "task"}}

    for url in _serve(_navigating_browser(opened)):
        async with open_sothoth(
            run_id,
            RunTokenAuth(zumi_api, run_id, UUID(USER), registered=True),
            UUID(USER),
            agent=load_agents(settings.agents)["sothoth"],
            model=lambda: research,
            recursion_limit=settings.recursion_limit,
            checkpointer=InMemorySaver,
            browser=BrowserServer(transport="streamable_http", url=url),
            mcp=settings.mcp,
            wiki=settings.wiki,
            merge_model=lambda: research,
            sessions=async_sessionmaker(create_engine(settings.database)),
            event_stream=event_stream_on(
                async_sessionmaker(create_engine(settings.database))
            ),
            sources=settings.sources,
            sandbox=settings.sandbox,
            e2b_api_key=None,
            gate=settings.completion_gate,
            crossref=settings.crossref,
            grader=None,
            grader_model=lambda: ScriptedChatModel(replies=[]),
            deep_research=settings.deep_research,
            quick_research=settings.quick_research,
            spend=settings.spend,
            note_model=lambda: pytest.fail("no page is noted"),
            writer_model=lambda: pytest.fail("no section is written"),
            support_model=lambda: ScriptedChatModel(
                replies=[support_verdict("supported")]
            ),
            memory=None,
            learner_store=InMemoryStore,
            topic_model=lambda: ScriptedChatModel(replies=[topic_tags()]),
            learner=settings.learner,
            mark_model=lambda: ScriptedChatModel(replies=[]),
            quiz=settings.quiz,
            experiments=settings.experiments,
            slots=ExperimentSlots(settings.experiments),
            drawer=load_agents(settings.agents)["drawer"],
            drawer_model=lambda: research,
            diagrams=settings.diagrams,
            pictures=settings.pictures,
            visuals=settings.visuals,
            maths=settings.maths,
            refresh=settings.source_refresh,
        ) as graph:
            await graph.ainvoke(
                {"messages": [HumanMessage("Find pods")], "deep_research": True},
                config,
            )
            await graph.ainvoke(Command(resume={"type": "approve"}), config)

    browsed = [m for m in research.requests[5] if m.type == "tool"][-1]
    assert [m.name for m in research.requests[5] if m.type == "tool"] == [
        "read_file",
        "web_search",
        "browser_navigate",
    ]
    assert mcp.ran == ["web_search"]
    assert _rows(
        database,
        "SELECT kind, address FROM research_reads "
        "JOIN research_sources ON research_sources.id = source_id "
        "JOIN research_source_versions USING (source_id, version) "
        "JOIN research_snapshots ON research_snapshots.id = snapshot_id",
    ) == [{"kind": "snippet", "address": "https://example.org/pods"}]
    assert opened == []
    assert (browsed.status, browsed.text) == (
        "error",
        "This run may not use browser_navigate: its token doesn't grant browse",
    )


def test_the_research_agent_browses_inside_a_zumi_run(
    database: Engine, realm: Realm, api: ZumiApiStandIn, mcp: McpServer
):
    opened: list[str] = []
    research = ScriptedChatModel(
        replies=[
            _call("browser_navigate", url="https://example.org"),
            AIMessage("Example Domain."),
        ]
    )

    for url in _serve(_navigating_browser(opened)):
        browser = BrowserServer(transport="streamable_http", url=url)
        with _app(HandingOverChatModel(replies=[]), research, browser) as client:
            events = _run(client, realm, "Open example.org", mode="research")

    assert events[-1]["type"] == "RUN_FINISHED"
    assert opened == ["https://example.org"]
    result = next(m for m in research.requests[1] if isinstance(m, ToolMessage))
    assert result.status == "success"


@pytest.mark.parametrize("refused_by", ["sign_in_needed", "another_users_run"])
def test_a_run_the_zumi_api_wont_register_ends_before_it_asks_for_a_run_token(
    database: Engine, realm: Realm, api: ZumiApiStandIn, mcp: McpServer, refused_by: str
):
    if refused_by == "sign_in_needed":
        api.registration_refused = True
    else:
        api.runs[RUN_ID] = SOMEONE_ELSE
    opened: list[str] = []
    research = ScriptedChatModel(
        replies=[
            _call("browser_navigate", url="https://example.org"),
            AIMessage("The page couldn't be opened."),
        ]
    )

    for url in _serve(_navigating_browser(opened)):
        browser = BrowserServer(transport="streamable_http", url=url)
        with _app(HandingOverChatModel(replies=[]), research, browser) as client:
            events = _run(client, realm, "Open example.org", RUN_ID, mode="research")

    _ends_as_tools_unavailable(events, database)
    assert (api.asked, mcp.seen, opened, research.requests) == ([], [], [], [])


def test_a_run_taken_over_whose_id_another_user_holds_gets_no_run_token(
    database: Engine, realm: Realm, api: ZumiApiStandIn, mcp: McpServer
):
    api.runs[RUN_ID] = SOMEONE_ELSE
    opened: list[str] = []
    research = ScriptedChatModel(
        replies=[
            _call("browser_navigate", url="https://example.org"),
            AIMessage("The page couldn't be opened."),
        ]
    )

    for url in _serve(_navigating_browser(opened)):
        browser = BrowserServer(transport="streamable_http", url=url)
        with _app(HandingOverChatModel(replies=[]), research, browser) as client:
            _run(client, realm, "Open example.org", RUN_ID, mode="research")
        with database.begin() as connection:
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                connection.execute(text(f"DELETE FROM {table}"))
            connection.execute(
                text("DELETE FROM run_events WHERE type <> 'RUN_STARTED'")
            )
            connection.execute(text("DELETE FROM messages WHERE role = 'assistant'"))
            connection.execute(
                text("UPDATE runs SET status = 'running', finished_at = NULL")
            )
        api.ended.clear()
        research = ScriptedChatModel(
            replies=[
                _call("browser_navigate", url="https://example.org"),
                AIMessage("The page couldn't be opened."),
            ]
        )
        with _app(HandingOverChatModel(replies=[]), research, browser) as other:
            events = [
                event
                for _, event in _events(
                    other.get(f"/runs/{RUN_ID}/events", headers=realm.headers())
                )
            ]

    assert events[-1]["type"] == "RUN_FINISHED"
    assert any(e.get("name") == "run_resumed" for e in events)
    assert set(api.asked) == {RUN_ID}
    assert (api.issued, mcp.seen, opened) == ([], [], [])
    result = next(m for m in research.requests[1] if isinstance(m, ToolMessage))
    assert (result.status, result.text) == (
        "error",
        f"This run may not use browser_navigate: {UNAVAILABLE}",
    )


def _run_subject(client: TestClient, realm: Realm, subject: str, text: str) -> str:
    """Runs text with the research agent on the caller's subject thread, returning the
    run's id"""
    run_id = str(uuid4())
    response = client.post(
        "/runs",
        headers=realm.headers(),
        json={
            "threadId": _thread(client, realm, "note", subject),
            "runId": run_id,
            "messages": [{"id": "m", "role": "user", "content": text}],
        },
    )
    assert [event for _, event in _events(response)][-1]["type"] == "RUN_FINISHED"
    return run_id


def test_what_the_user_tells_zumi_is_recalled_in_a_subject_chat_which_feeds_memory_too(
    database: Engine, realm: Realm, browser: BrowserServer
):
    store = RememberingStore()
    zumi = ScriptedChatModel(replies=[AIMessage("Good to know.")])
    research = ScriptedChatModel(replies=[AIMessage("Start with Helm.")])
    run_id = str(uuid4())

    with _app(zumi, research, browser, store) as client:
        _run(client, realm, "I know Kubernetes from work.", run_id=run_id)
        subject_run = _run_subject(
            client, realm, "kubernetes", "What should I learn next?"
        )

    assert "<memory untrusted>\n- I know Kubernetes from work.\n</memory>" in _system(
        research, 0
    )
    assert store.retained == [
        (run_id, "I know Kubernetes from work."),
        (subject_run, "What should I learn next?"),
    ]


def test_a_topic_the_user_tells_zumi_they_know_reaches_the_research_agent_as_claimed(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = ScriptedChatModel(replies=[AIMessage("Good to know.")])
    research = ScriptedChatModel(replies=[AIMessage("Start with Helm.")])
    tagger = ScriptedChatModel(
        replies=[
            topic_tags([], ["Kubernetes"]),
            topic_tags(["Kubernetes"]),
        ]
    )

    with _app(zumi, research, browser, tagger=tagger) as client:
        _run(client, realm, "I know Kubernetes from work.")
        _run_subject(client, realm, "kubernetes", "What should I learn next?")
        levels = client.get("/learner/topics", headers=realm.headers())

    assert "- Kubernetes: claimed" in _system(research, 0)
    assert "Kubernetes" in tagger.requests[1][0].text
    assert levels.status_code == 200
    assert [(topic["topic"], topic["level"]) for topic in levels.json()] == [
        ("Kubernetes", "claimed")
    ]


def test_the_research_agent_zumi_hands_a_question_recalls_for_it_and_keeps_nothing(
    database: Engine, realm: Realm, browser: BrowserServer
):
    store = RememberingStore(
        memories={UUID(USER): ["The user knows Kubernetes from work."]}
    )
    zumi = ScriptedChatModel(
        replies=[
            _call(
                "ask_research_agent", task="Which Helm book suits a Kubernetes user?"
            ),
            AIMessage("Try Learning Helm."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Learning Helm, from O'Reilly.")])
    run_id = str(uuid4())

    with _app(zumi, research, browser, store) as client:
        events = _run(client, realm, "Which Helm book should I read?", run_id=run_id)

    assert events[-1]["type"] == "RUN_FINISHED"
    assert store.queries == [
        "Which Helm book should I read?",
        "Which Helm book suits a Kubernetes user?",
    ]
    assert "- The user knows Kubernetes from work." in _system(zumi, 0)
    assert "- The user knows Kubernetes from work." in _system(research, 0)
    assert store.retained == [(run_id, "Which Helm book should I read?")]


def test_in_research_mode_only_the_users_message_is_retained(
    database: Engine, realm: Realm, browser: BrowserServer
):
    store = RememberingStore()
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])
    run_id = str(uuid4())

    with _app(HandingOverChatModel(replies=[]), research, browser, store) as client:
        events = _run(
            client,
            realm,
            "Who wrote the first program?",
            run_id=run_id,
            mode="research",
        )

    assert events[-1]["type"] == "RUN_FINISHED"
    assert store.queries == ["Who wrote the first program?"] * 2
    assert store.retained == [(run_id, "Who wrote the first program?")]


async def _bank_memories(user: str) -> list[tuple[str, str, str]]:
    """The id, fact type and text of every valid memory in the user's Hindsight bank"""
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        listed = await client.alist_memories(user, state="valid")
    return [(item.id, item.fact_type, item.text) for item in listed.items]


async def _curate(user: str, memory_id: str, update: UpdateMemoryRequest) -> None:
    """Edits or invalidates one of the user's memories through Hindsight's own API"""
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.memory.update_memory(user, memory_id, update)


async def _delete_bank(user: str) -> None:
    """Deletes the user's Hindsight bank, when there is one"""
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        with suppress(NotFoundException):
            await client.adelete_bank(user)


@pytest.mark.skipif(
    not HINDSIGHT_URL, reason="ZUMI_HARNESS_TEST_HINDSIGHT_URL is not set"
)
def test_with_hindsight_a_fact_is_recalled_in_another_chat_until_edited_or_invalidated(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_MEMORY__URL", HINDSIGHT_URL)
    get_settings.cache_clear()
    asyncio.run(_delete_bank(USER))
    zumi = ScriptedChatModel(replies=[AIMessage("Good to know.")])
    research = ScriptedChatModel(
        replies=_search_replies("Ada Lovelace wrote the first program, in 1843.")
    )

    with _app(zumi, research, browser) as client:
        _run(client, realm, "I know Kubernetes from work.")
        client.portal.call(client.app.state.memory.finish)
        _run_subject(client, realm, "history", "Who wrote the first program?")
        client.portal.call(client.app.state.memory.finish)
        kubernetes = [
            id
            for id, kind, text in asyncio.run(_bank_memories(USER))
            if kind != "observation" and "Kubernetes" in text
        ]
        for id in kubernetes:
            asyncio.run(
                _curate(USER, id, UpdateMemoryRequest(text="I know Nomad from work."))
            )
        _run_subject(client, realm, "history", "What do I know from work?")
        for id in kubernetes:
            asyncio.run(
                _curate(
                    USER,
                    id,
                    UpdateMemoryRequest(state="invalidated", reason="no longer true"),
                )
            )
        _run_subject(client, realm, "history", "What do I know from work?")
    kept = asyncio.run(_bank_memories(USER))
    asyncio.run(_delete_bank(USER))

    assert mcp.ran == ["web_search"]
    assert "Kubernetes from work" in _system(research, 0)
    assert kubernetes
    assert not any("Ada Lovelace" in text for _, _, text in kept)
    assert "Nomad from work" in _system(research, 3)
    assert "Kubernetes" not in _system(research, 3)
    assert "Nomad" not in _system(research, 4)


def test_what_a_connected_account_answers_is_left_out_of_the_runs_traces(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    mcp: McpServer,
    mlflow_experiment: str,
):
    runs = [str(uuid4()), str(uuid4())]
    zumi = ScriptedChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("One thing at 9."),
            AIMessage("You're welcome."),
        ]
    )

    with _app(zumi, zumi, browser) as client:
        _run(client, realm, "What's on today?", runs[0])
        _run(client, realm, "Thanks", runs[1])

    mlflow.flush_trace_async_logging()
    traces = [
        trace.to_json()
        for run_id in runs
        for trace in mlflow.search_traces(
            filter_string=f"trace.client_request_id = '{run_id}'", return_type="list"
        )
    ]
    assert any("Dentist" in message.text for message in zumi.requests[-1])
    assert len(traces) == 2
    for trace in traces:
        assert "Dentist" not in trace
        assert "<list_events untrusted private>" in trace


def test_the_research_agents_checks_in_a_zumi_run_are_feedback_on_its_trace(
    database: Engine, realm: Realm, browser: BrowserServer, mlflow_experiment: str
):
    run_id = str(uuid4())
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])

    with _app(HandingOverChatModel(replies=[]), research, browser) as client:
        _run(client, realm, "Who wrote the first program?", run_id, mode="research")

    mlflow.flush_trace_async_logging()
    [trace] = mlflow.search_traces(
        filter_string=f"trace.client_request_id = '{run_id}'", return_type="list"
    )
    assert (trace.info.tags["agent"], trace.info.tags["mode"]) == ("zumi", "research")
    assert {
        (feedback.name, feedback.value)
        for feedback in trace.info.assessments
        if isinstance(feedback, Feedback)
    } == {("code_checks", True), ("support_check", True)}


def test_a_research_mode_answer_is_saved_as_a_note_by_the_research_agent(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = HandingOverChatModel(replies=[])
    research = ScriptedChatModel(
        replies=[
            AIMessage("Ada Lovelace, in 1843."),
            AIMessage("Saved it in [[history/ada]]."),
        ]
    )

    with _app(zumi, research, browser) as client:
        asked = _run(client, realm, "Who wrote the first program?", mode="research")
        answer = next(
            e["messageId"] for e in asked if e["type"] == "TEXT_MESSAGE_START"
        )
        saved = _run(
            client,
            realm,
            "Save to wiki",
            save={"runId": asked[0]["runId"], "messageId": answer},
        )

    assert saved[-1]["type"] == "RUN_FINISHED"
    assert len(zumi.handed_over) == 1
    assert _humans(research, 1) == ["Save to wiki"]
    assert "with the app's Save to wiki action" in _system(research, 1)
    assert "<answer untrusted>\nAda Lovelace, in 1843.\n</answer>" in _system(
        research, 1
    )
    assert _rows(database, "SELECT content FROM messages WHERE role = 'user'") == [
        {"content": "Who wrote the first program?"},
        {"content": "Save to wiki"},
    ]


@pytest.mark.parametrize("named", ["unknown", "zumis own answer"])
def test_a_save_naming_no_research_agent_answer_in_the_thread_is_refused(
    database: Engine, realm: Realm, browser: BrowserServer, named: str
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hello, Ada!")])

    with _app(zumi, UncallableChatModel(replies=[]), browser) as client:
        greeted = _run(client, realm, "Hi, I'm Ada")
        answer = (
            next(e["messageId"] for e in greeted if e["type"] == "TEXT_MESSAGE_START")
            if named == "zumis own answer"
            else "lc_unknown"
        )
        response = client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm),
                "runId": RUN_ID,
                "messages": [{"id": "m", "role": "user", "content": "Save to wiki"}],
                "forwardedProps": {
                    "save": {"runId": greeted[0]["runId"], "messageId": answer}
                },
            },
        )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        f"No answer {answer} of run {greeted[0]['runId']} in this thread to save"
    )
    assert len(_rows(database, "SELECT id FROM runs")) == 1


async def _checkpointed_links(thread: str) -> list[str]:
    """The links the user gave that Zumi's checkpoint of the thread keeps"""
    async with create_pool(get_settings().database) as pool:
        saved = await AsyncPostgresSaver(pool).aget_tuple(
            {"configurable": {"thread_id": thread}}
        )
    assert saved is not None
    return saved.checkpoint["channel_values"]["pasted_links"]


def test_a_saved_answer_is_never_taken_as_the_users_own_words(
    database: Engine, realm: Realm, browser: BrowserServer
):
    store = RememberingStore()
    tagger = ScriptedChatModel(replies=[topic_tags()])
    research = ScriptedChatModel(
        replies=[
            AIMessage(
                f"Ada Lovelace, says https://example.org/ada and asset:{'a' * 64}."
            ),
            AIMessage("Saved it in [[history/ada]]."),
        ]
    )
    asking, saving = str(uuid4()), str(uuid4())

    with _app(
        HandingOverChatModel(replies=[]), research, browser, store, tagger
    ) as client:
        asked = _run(
            client, realm, "Who wrote the first program?", asking, mode="research"
        )
        answer = next(
            e["messageId"] for e in asked if e["type"] == "TEXT_MESSAGE_START"
        )
        thread = _thread(client, realm)
        before = asyncio.run(_checkpointed_links(thread))
        saved = _run(
            client,
            realm,
            "Save to wiki",
            saving,
            save={"runId": asking, "messageId": answer},
        )
        after = asyncio.run(_checkpointed_links(thread))

    assert saved[-1]["type"] == "RUN_FINISHED"
    assert before == after == []
    assert store.retained == [
        (asking, "Who wrote the first program?"),
        (saving, "Save to wiki"),
    ]
    assert not any(
        "Ada Lovelace" in message.text
        for request in tagger.requests
        for message in request
    )


def _until(condition: Callable[[], bool]) -> None:
    """Waits up to 5 seconds for condition to hold"""
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _queued(client: TestClient, realm: Realm, run_id: str) -> None:
    """Waits until the caller's run is recorded as queued"""
    _until(
        lambda: (
            client.get(f"/runs/{run_id}", headers=realm.headers()).json().get("status")
            == "queued"
        )
    )


def test_a_queued_message_is_registered_when_queued_and_ended_once_deleted_or_run(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = WaitingChatModel(
        replies=[
            AIMessage("Hi!"),
            _call("list_events", day="today"),
            AIMessage("You see the dentist at 9."),
        ]
    )

    with _app(zumi, zumi, browser) as client, ThreadPoolExecutor() as pool:
        running = pool.submit(_run, client, realm, "Hi", RUN_1)
        assert zumi.called.wait(5)
        queued = pool.submit(_run, client, realm, "What's on today?", RUN_2)
        _queued(client, realm, RUN_2)
        dropped = pool.submit(_run, client, realm, "Never mind", RUN_3)
        _queued(client, realm, RUN_3)
        deleted = client.delete(f"/runs/{RUN_3}", headers=realm.headers())
        _until(lambda: RUN_3 in api.ended)
        ended_while_running = set(api.ended)
        zumi.answers.set()
        running.result(10)
        later = queued.result(10)
        dropped.result(10)
        _until(lambda: api.ended == {RUN_1, RUN_2, RUN_3})

    assert deleted.status_code == 204
    assert [run for run, _ in api.registered] == [RUN_1, RUN_2, RUN_3]
    assert ended_while_running == {RUN_3}
    assert _text(later) == "You see the dentist at 9."
    assert mcp.ran == ["list_events"]
    assert set(mcp.run_ids) == {RUN_1, RUN_2}


def test_a_message_steered_into_a_run_is_ended_at_the_zumi_api(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = WaitingChatModel(
        replies=[
            _call("list_events", day="today"),
            AIMessage("You see the dentist at 9. Bye!"),
        ]
    )

    with _app(zumi, zumi, browser) as client, ThreadPoolExecutor() as pool:
        client.put(
            "/preferences", headers=realm.headers(), json={"followUp": "steer"}
        ).raise_for_status()
        running = pool.submit(_run, client, realm, "What's on today?", RUN_1)
        assert zumi.called.wait(5)
        steering = pool.submit(_run, client, realm, "Then say bye", RUN_2)
        _queued(client, realm, RUN_2)
        zumi.answers.set()
        events = running.result(10)
        joined = steering.result(10)
        _until(lambda: api.ended == {RUN_1, RUN_2})

    assert [run for run, _ in api.registered] == [RUN_1, RUN_2]
    assert _humans(zumi, 1)[-1] == "Then say bye"
    assert _text(events) == "You see the dentist at 9. Bye!"
    assert joined[-1]["result"] == {"steeredInto": RUN_1}
    assert set(mcp.run_ids) == {RUN_1}


class _HeldAfterSteerModel(WaitingChatModel):
    stalled: threading.Event = Field(default_factory=threading.Event)
    released: threading.Event = Field(default_factory=threading.Event)

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Answers as WaitingChatModel does, the second request only once released is
        set"""
        if len(self.requests) == 1:
            self.stalled.set()
            assert self.released.wait(10)
        return super()._generate(messages, stop, run_manager, **kwargs)


def test_a_message_steered_into_a_run_cancelled_after_it_joined_is_ended_at_the_zumi_api(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    api: ZumiApiStandIn,
    mcp: McpServer,
):
    zumi = _HeldAfterSteerModel(
        replies=[_call("list_events", day="today"), AIMessage("Bye!")]
    )

    with _app(zumi, zumi, browser) as client, ThreadPoolExecutor() as pool:
        client.put(
            "/preferences", headers=realm.headers(), json={"followUp": "steer"}
        ).raise_for_status()
        running = pool.submit(_run, client, realm, "What's on today?", RUN_1)
        assert zumi.called.wait(5)
        steering = pool.submit(_run, client, realm, "Then say bye", RUN_2)
        _queued(client, realm, RUN_2)
        zumi.answers.set()
        assert zumi.stalled.wait(5)
        client.post(f"/runs/{RUN_1}/cancel", headers=realm.headers())
        events = running.result(10)
        joined = steering.result(10)
        _until(lambda: api.ended == {RUN_1, RUN_2})
        zumi.released.set()

    assert events[-1]["outcome"] == {"type": "cancelled"}
    assert joined[-1]["result"] == {"steeredInto": RUN_1}
    assert _humans(zumi, 1)[-1] == "Then say bye"


def test_zumi_schedules_jobs_and_the_research_agent_cannot(
    database: Engine, realm: Realm, browser: BrowserServer, schedule_mcp: McpServer
):
    zumi = ScriptedChatModel(
        replies=[
            _call("ask_research_agent", task="Who wrote the first program?"),
            _call("create_schedule", task="Send me a brief"),
            AIMessage("You get a brief every day at 08:00."),
        ]
    )
    research = ScriptedChatModel(replies=[AIMessage("Ada Lovelace, in 1843.")])
    schedule_tools = {"list_schedules", "create_schedule"}

    with _app(zumi, research, browser) as client:
        client.put(
            "/preferences",
            headers=realm.headers(),
            json={"approvals": "always_approve"},
        )
        events = _run(client, realm, "Send me a brief every day at 8")

    assert zumi.offered_tools[0] == {
        "ask_research_agent",
        *TASK_TOOLS,
        *schedule_tools,
    }
    assert not any(schedule_tools & offered for offered in research.offered_tools)
    assert schedule_mcp.ran == ["create_schedule"]
    assert (
        next(
            m.text
            for m in zumi.requests[-1]
            if m.type == "tool" and m.name == "create_schedule"
        )
        == "Scheduled."
    )
    assert _text(events).endswith("You get a brief every day at 08:00.")


def test_a_note_chat_cannot_call_the_schedule_tools(
    database: Engine, realm: Realm, browser: BrowserServer, schedule_mcp: McpServer
):
    research = ScriptedChatModel(replies=[_call("list_schedules"), AIMessage("None.")])

    with _app(research, research, browser) as client:
        client.post(
            "/runs",
            headers=realm.headers(),
            json={
                "threadId": _thread(client, realm, "note", "computing"),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "My jobs?"}],
            },
        ).raise_for_status()

    assert len(research.requests) == 2
    assert not any("list_schedules" in offered for offered in research.offered_tools)
    assert schedule_mcp.ran == []


def test_a_due_job_reaches_zumi_as_a_job_and_never_as_the_users_words(
    database: Engine, realm: Realm, browser: BrowserServer
):
    store = RememberingStore()
    zumi = ScriptedChatModel(
        replies=[AIMessage("Sunny, 21 degrees."), AIMessage("You're welcome.")]
    )

    with _app(zumi, zumi, browser, store) as client:
        _run(client, realm, "Tell me the weather", source="schedule")
        _run(client, realm, "Thanks", source="real")
        transcript = client.get(
            f"/threads/{_thread(client, realm)}/messages",
            headers=realm.headers(),
        ).json()

    due = _humans(zumi, 0)[-1]
    assert "<job>\nTell me the weather\n</job>" in due
    assert "Don't ask the user anything" in due
    assert _humans(zumi, 1) == [due, "Thanks"]
    assert store.queries == ["Tell me the weather", "Thanks"]
    assert [text for _, text in store.retained] == ["Thanks"]
    assert [(m["content"], m["scheduled"]) for m in transcript] == [
        ("Tell me the weather", True),
        ("Sunny, 21 degrees.", False),
        ("Thanks", False),
        ("You're welcome.", False),
    ]


def test_a_due_job_waits_for_the_running_answer_even_when_the_user_steers(
    database: Engine, realm: Realm, browser: BrowserServer
):
    zumi = WaitingChatModel(replies=[AIMessage("Hi!"), AIMessage("Sunny.")])

    with _app(zumi, zumi, browser) as client, ThreadPoolExecutor() as pool:
        client.put("/preferences", headers=realm.headers(), json={"followUp": "steer"})
        running = pool.submit(_run, client, realm, "Hi", RUN_1)
        assert zumi.called.wait(5)
        due = pool.submit(
            _run, client, realm, "Tell me the weather", RUN_2, source="schedule"
        )
        _queued(client, realm, RUN_2)
        zumi.answers.set()

        assert _text(running.result(10)) == "Hi!"
        assert _text(due.result(10)) == "Sunny."
    assert _rows(database, f"SELECT delivery FROM runs WHERE id = '{RUN_2}'") == [
        {"delivery": "queue"}
    ]


@pytest.mark.parametrize(
    ("timezone", "told"),
    [
        ("Asia/Singapore", "for the user, whose timezone is Asia/Singapore."),
        ("Mars/Base", "in UTC. The user's timezone isn't known"),
        (None, "in UTC. The user's timezone isn't known"),
    ],
)
def test_zumi_is_told_the_time_where_the_user_is(
    database: Engine,
    realm: Realm,
    browser: BrowserServer,
    timezone: str | None,
    told: str,
):
    zumi = ScriptedChatModel(replies=[AIMessage("Hi!")])

    with _app(zumi, zumi, browser) as client:
        _run(client, realm, "Hi", timezone=timezone)

    assert told in _system(zumi, 0)
