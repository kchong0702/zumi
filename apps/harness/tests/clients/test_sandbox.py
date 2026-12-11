import asyncio
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override
from uuid import uuid4

import pytest
from dependency_injector import providers
from e2b import ALL_TRAFFIC
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import StructuredTool
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr
from sqlalchemy import Engine

from src.agents import Agent, build_agent
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser
from src.app.agui import ServedAgent
from src.app.app import create_app
from src.app.container import Container
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    AgentSettings,
    BrowserSandbox,
    HttpEgress,
    SandboxSettings,
    SocksEgress,
)
from tests.conftest import DATABASE_URL, Realm, ScriptedChatModel

E2B_KEY = SecretStr("e2b-team-key")
PROXY_PASSWORD = "egress-password"
SOCKS = SocksEgress(
    kind="socks5",
    address="egress.example.com:1080",
    password=SecretStr(PROXY_PASSWORD),
)
HTTP = HttpEgress(kind="http", url="http://10.0.0.5:3128")
GREETER = AgentSettings(
    name="greeter",
    path=Path(__file__).parents[1] / "agents/fixtures/greeter/profile.yaml",
    family="openai",
    model="gpt-6-luna",
)


@dataclass
class FakeSandbox:
    sandbox_id: str
    created_with: dict[str, object]
    commands_started: threading.Event
    commands_wait: bool
    ran: list[str] = field(default_factory=list)
    killed: bool = False
    traffic_access_token: str = "traffic-token"
    connection_config: SimpleNamespace = field(
        default_factory=lambda: SimpleNamespace(debug=True)
    )

    def __post_init__(self) -> None:
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read)

    async def _run(self, command: str, cwd: str, timeout: int) -> SimpleNamespace:
        """Runs command as E2B's commands.run would, waiting forever when told to"""
        self.ran.append(command)
        self.commands_started.set()
        while self.commands_wait:
            await asyncio.sleep(0.01)
        return SimpleNamespace(stdout=f"ran {command}", stderr="", exit_code=0)

    async def _read(self, path: str) -> str:
        """Chromium's DevToolsActivePort, as the browser template writes it"""
        return "9222\n/devtools/browser/fake-browser"

    def get_host(self, port: int) -> str:
        return "127.0.0.1:9"

    async def kill(self) -> None:
        self.killed = True


@dataclass
class FakeE2B:
    commands_wait: bool = False
    kill_fails: bool = False
    sandboxes: list[FakeSandbox] = field(default_factory=list)
    commands_started: threading.Event = field(default_factory=threading.Event)

    async def create(self, **kwargs: object) -> FakeSandbox:
        """Starts a sandbox as AsyncSandbox.create does, after a pause"""
        await asyncio.sleep(0.01)
        sandbox = FakeSandbox(
            f"sbx-{len(self.sandboxes)}",
            kwargs,
            self.commands_started,
            self.commands_wait,
        )
        if self.kill_fails:
            sandbox.kill = _unreachable
        self.sandboxes.append(sandbox)
        return sandbox


async def _unreachable() -> None:
    raise ConnectionError("E2B is unreachable")


async def test_a_sandbox_starts_on_first_use_once_and_stops_on_exit():
    e2b = FakeE2B()

    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, create=e2b.create
    ) as sandbox:

        async def run(command: str) -> str:
            return (await (await sandbox.backend()).aexecute(command)).output

        assert e2b.sandboxes == []
        outputs = await asyncio.gather(run("python -V"), run("echo hi"))
        assert len(e2b.sandboxes) == 1
        assert not e2b.sandboxes[0].killed

    assert outputs == ["ran python -V", "ran echo hi"]
    assert e2b.sandboxes[0].killed


async def test_a_sandbox_never_used_never_starts():
    e2b = FakeE2B()

    async with open_sandbox(SandboxSettings(), "zumi-code", E2B_KEY, create=e2b.create):
        pass

    assert e2b.sandboxes == []


async def test_a_sandbox_is_stopped_when_the_run_fails_or_is_cancelled():
    failing = FakeE2B()
    with pytest.raises(RuntimeError, match="model overloaded"):
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, create=failing.create
        ) as sandbox:
            await sandbox.start()
            raise RuntimeError("model overloaded")

    cancelled = FakeE2B(commands_wait=True)

    async def run() -> None:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, create=cancelled.create
        ) as sandbox:
            await (await sandbox.backend()).aexecute("sleep forever")

    task = asyncio.create_task(run())
    while not cancelled.commands_started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert failing.sandboxes[0].killed
    assert cancelled.sandboxes[0].killed


async def test_a_sandbox_e2b_cannot_stop_ends_the_run_quietly():
    e2b = FakeE2B(kill_fails=True)

    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, create=e2b.create
    ) as sandbox:
        await sandbox.start()

    assert len(e2b.sandboxes) == 1


@pytest.mark.parametrize(
    ("egress", "network", "envs"),
    [
        (None, {"deny_out": [ALL_TRAFFIC], "allow_public_traffic": False}, {}),
        (
            SOCKS,
            {
                "allow_out": ["*"],
                "deny_out": [ALL_TRAFFIC],
                "egress_proxy": {
                    "address": "egress.example.com:1080",
                    "username": "sandbox",
                    "password": PROXY_PASSWORD,
                },
                "allow_public_traffic": False,
            },
            {},
        ),
        (
            HTTP,
            {
                "allow_out": ["10.0.0.5"],
                "deny_out": [ALL_TRAFFIC],
                "allow_public_traffic": False,
            },
            {
                "HTTP_PROXY": "http://10.0.0.5:3128/",
                "HTTPS_PROXY": "http://10.0.0.5:3128/",
                "http_proxy": "http://10.0.0.5:3128/",
                "https_proxy": "http://10.0.0.5:3128/",
            },
        ),
        (
            HttpEgress(kind="http", url="http://[fd00::5]:3128"),
            {
                "allow_out": ["fd00::5"],
                "deny_out": [ALL_TRAFFIC],
                "allow_public_traffic": False,
            },
            {
                "HTTP_PROXY": "http://[fd00::5]:3128/",
                "HTTPS_PROXY": "http://[fd00::5]:3128/",
                "http_proxy": "http://[fd00::5]:3128/",
                "https_proxy": "http://[fd00::5]:3128/",
            },
        ),
    ],
)
async def test_a_sandbox_reaches_the_internet_only_through_the_egress_proxy_and_holds_no_secret(
    egress: SocksEgress | HttpEgress | None,
    network: dict[str, object],
    envs: dict[str, str],
):
    e2b = FakeE2B()
    settings = SandboxSettings(
        domain="e2b.homelab.example", timeout_s=120, egress=egress
    )

    async with open_sandbox(
        settings, "zumi-code", E2B_KEY, create=e2b.create
    ) as sandbox:
        await sandbox.start()

    assert e2b.sandboxes[0].created_with == {
        "template": "zumi-code",
        "timeout": 120,
        "envs": envs,
        "network": network,
        "api_key": "e2b-team-key",
        "domain": "e2b.homelab.example",
    }


async def test_the_browser_runs_in_its_own_sandbox_driven_over_cdp_and_stops_with_it():
    e2b = FakeE2B()
    settings = SandboxSettings(egress=SOCKS)

    async with open_browser(
        BrowserSandbox(transport="e2b"), settings, E2B_KEY, e2b.create
    ) as tools:
        names = {tool.name for tool in tools}
        navigate = next(tool for tool in tools if tool.name == "browser_navigate")
        opened = str(await navigate.ainvoke({"url": "https://example.com"}))
        assert not e2b.sandboxes[0].killed

    assert names == BROWSER_TOOLS
    assert "ws://127.0.0.1:9/devtools/browser/fake-browser" in opened
    [sandbox] = e2b.sandboxes
    assert sandbox.created_with["template"] == "zumi-browser"
    assert sandbox.created_with["envs"] == {}
    assert sandbox.created_with["network"] == {
        "allow_out": ["*"],
        "deny_out": [ALL_TRAFFIC],
        "egress_proxy": {
            "address": "egress.example.com:1080",
            "username": "sandbox",
            "password": PROXY_PASSWORD,
        },
        "mask_request_host": "localhost:${PORT}",
        "allow_public_traffic": False,
    }
    assert sandbox.killed


class FailingAfterTheTool(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        if self.requests:
            raise RuntimeError("model overloaded")
        return super()._generate(*args, **kwargs)


def _sandboxed_greeter(
    container: Container, model: ScriptedChatModel, e2b: FakeE2B
) -> ServedAgent:
    """The greeter with a tool that runs a command in the run's sandbox"""

    @asynccontextmanager
    async def open_graph(_: RunTokenAuth | None) -> AsyncIterator[CompiledStateGraph]:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, create=e2b.create
        ) as sandbox:

            async def run_in_sandbox(command: str) -> str:
                """Runs a shell command in the run's sandbox"""
                return (await (await sandbox.backend()).aexecute(command)).output

            yield build_agent(
                Agent.load(GREETER),
                model=model,
                recursion_limit=15,
                tools=[StructuredTool.from_function(coroutine=run_in_sandbox)],
                checkpointer=container.checkpointer(),
            )

    return ServedAgent(name="greeter", model_provider="openai", open_graph=open_graph)


def _client(model: ScriptedChatModel, e2b: FakeE2B) -> TestClient:
    container = Container()
    container.agents.override(
        providers.List(providers.Object(_sandboxed_greeter(container, model, e2b)))
    )
    return TestClient(create_app(container))


def _post_run(client: TestClient, realm: Realm, run_id: str) -> list[str]:
    """Runs a turn on the caller's general thread and returns its event types"""
    thread = client.post(
        "/greeter/threads", headers=realm.headers(), json={"kind": "general"}
    ).json()["id"]
    response = client.post(
        "/greeter",
        headers=realm.headers(),
        json={
            "threadId": thread,
            "runId": run_id,
            "messages": [{"id": "m", "role": "user", "content": "Run it"}],
        },
    )
    return [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def _sandbox_call(command: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "run_in_sandbox", "args": {"command": command}, "id": "c-1"}
        ],
    )


@pytest.mark.parametrize("uses_sandbox", [True, False])
@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_run_starts_a_sandbox_only_when_a_tool_uses_it_and_stops_it_when_it_ends(
    database: Engine, realm: Realm, uses_sandbox: bool
):
    e2b = FakeE2B()
    replies = [_sandbox_call("python -V")] if uses_sandbox else []
    model = ScriptedChatModel(replies=[*replies, AIMessage("Done.")])

    with _client(model, e2b) as client:
        events = _post_run(client, realm, str(uuid4()))

    assert '"RUN_FINISHED"' in events[-1]
    if uses_sandbox:
        [sandbox] = e2b.sandboxes
        assert sandbox.ran == ["python -V"]
        assert sandbox.killed
        assert any("ran python -V" in event for event in events)
    else:
        assert e2b.sandboxes == []


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_run_that_fails_after_using_its_sandbox_stops_it(
    database: Engine, realm: Realm
):
    e2b = FakeE2B()

    with _client(FailingAfterTheTool(replies=[_sandbox_call("ls")]), e2b) as client:
        events = _post_run(client, realm, str(uuid4()))

    assert '"RUN_ERROR"' in events[-1]
    assert e2b.sandboxes[0].killed


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_run_cancelled_while_its_sandbox_runs_a_command_stops_it(
    database: Engine, realm: Realm
):
    e2b = FakeE2B(commands_wait=True)
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[_sandbox_call("sleep 600"), AIMessage("Done.")])

    with _client(model, e2b) as client, ThreadPoolExecutor(1) as pool:
        streamed = pool.submit(_post_run, client, realm, run_id)
        assert e2b.commands_started.wait(10)
        cancelled = client.post(
            f"/greeter/runs/{run_id}/cancel", headers=realm.headers()
        )
        events = streamed.result(10)

    assert cancelled.status_code == 202
    assert '"cancelled"' in events[-1]
    assert e2b.sandboxes[0].killed
