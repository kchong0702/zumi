import asyncio
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, override
from uuid import UUID, uuid4

import pytest
from dependency_injector import providers
from e2b import ALL_TRAFFIC, AsyncSandbox
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from langchain_core.tools import StructuredTool
from langgraph.graph.state import CompiledStateGraph
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.agents import Agent, build_agent
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser
from src.app.agui import Executable
from src.app.app import create_app
from src.app.container import Container
from src.clients.errors import SandboxClosed
from src.clients.sandbox import PRIVATE_RANGES, open_sandbox
from src.core.config import (
    AgentSettings,
    BrowserSandbox,
    E2BBrowser,
    ModelSettings,
    SandboxSettings,
    get_settings,
)
from src.features.runs.usage import save_sandbox
from src.features.threads.enums import ThreadKind
from tests.conftest import (
    DAILY_LIMIT,
    DATABASE_URL,
    USER,
    Realm,
    ScriptedChatModel,
    unbilled,
)

E2B_KEY = SecretStr("e2b-team-key")
RUN_ID = uuid4()
GREETER = AgentSettings(
    name="greeter",
    path=Path(__file__).parents[1] / "agents/fixtures/greeter/profile.yaml",
    model="gpt-6-luna",
)
GPT = ModelSettings(family="openai", provider="openai")


@dataclass
class FakeSandbox:
    sandbox_id: str
    created_with: dict[str, object]
    e2b: "FakeE2B"
    ran: list[str] = field(default_factory=list)
    killed: bool = False
    traffic_access_token: str = "traffic-token"

    def __post_init__(self) -> None:
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read)

    async def _run(self, command: str, cwd: str, timeout: int) -> SimpleNamespace:
        """Runs command as E2B's commands.run would, waiting while told to"""
        self.ran.append(command)
        self.e2b.commands_started.set()
        while self.e2b.commands_wait:
            await asyncio.sleep(0.01)
        return SimpleNamespace(stdout=f"ran {command}", stderr="", exit_code=0)

    async def _read(self, path: str) -> str:
        """Chromium's DevToolsActivePort, as the browser template writes it"""
        return "9222\n/devtools/browser/fake-browser"

    def get_host(self, port: int) -> str:
        return "127.0.0.1:9"

    async def get_info(self) -> SimpleNamespace:
        """The sandbox's size, as E2B reports it"""
        while self.e2b.info_wait:
            await asyncio.sleep(0.01)
        if self.killed:
            raise ConnectionError("The sandbox is gone")
        if self.e2b.info_fails:
            raise ConnectionError("E2B is unreachable")
        return SimpleNamespace(cpu_count=4, memory_mb=2048)

    async def kill(self) -> None:
        """Kills the sandbox as E2B would, waiting while told to"""
        if self.e2b.kill_fails:
            raise ConnectionError("E2B is unreachable")
        self.e2b.killing.set()
        while self.e2b.kill_wait:
            await asyncio.sleep(0.01)
        self.killed = True


@dataclass
class FakeE2B:
    create_wait: bool = False
    commands_wait: bool = False
    info_wait: bool = False
    info_fails: bool = False
    kill_wait: bool = False
    kill_fails: bool = False
    create_fails: bool = False
    sandboxes: list[FakeSandbox] = field(default_factory=list)
    commands_started: threading.Event = field(default_factory=threading.Event)
    killing: threading.Event = field(default_factory=threading.Event)

    async def create(self, **kwargs: object) -> FakeSandbox:
        """Starts a sandbox as AsyncSandbox.create does: E2B makes it, then answers
        after a pause, or once no longer told to wait"""
        sandbox = FakeSandbox(f"sbx-{len(self.sandboxes)}", kwargs, self)
        self.sandboxes.append(sandbox)
        await asyncio.sleep(0.01)
        while self.create_wait:
            await asyncio.sleep(0.01)
        if self.create_fails:
            self.create_fails = False
            raise ConnectionError("E2B is unreachable")
        return sandbox


@pytest.fixture
def e2b(monkeypatch: pytest.MonkeyPatch) -> FakeE2B:
    """A fake E2B that AsyncSandbox.create starts sandboxes on"""
    fake = FakeE2B()
    monkeypatch.setattr(AsyncSandbox, "create", fake.create)
    return fake


async def test_a_sandbox_starts_on_first_use_once_and_stops_on_exit(e2b: FakeE2B):
    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:

        async def run(command: str) -> str:
            return (await (await sandbox.backend()).aexecute(command)).output

        assert e2b.sandboxes == []
        outputs = await asyncio.gather(run("python -V"), run("echo hi"))
        assert len(e2b.sandboxes) == 1
        assert not e2b.sandboxes[0].killed

    assert outputs == ["ran python -V", "ran echo hi"]
    assert e2b.sandboxes[0].killed


async def test_a_sandbox_never_used_never_starts(e2b: FakeE2B):
    async with open_sandbox(SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled):
        pass

    assert e2b.sandboxes == []


async def test_a_sandbox_is_stopped_when_the_run_fails_or_is_cancelled(e2b: FakeE2B):
    with pytest.raises(RuntimeError, match="model overloaded"):
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
        ) as sandbox:
            await sandbox.start()
            raise RuntimeError("model overloaded")

    e2b.commands_wait = True

    async def run() -> None:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
        ) as sandbox:
            await (await sandbox.backend()).aexecute("sleep forever")

    task = asyncio.create_task(run())
    while not e2b.commands_started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    failed, cancelled = e2b.sandboxes
    assert failed.killed
    assert cancelled.killed


async def test_a_run_cancelled_while_its_sandbox_starts_still_stops_it(e2b: FakeE2B):
    e2b.create_wait = True

    async def run() -> None:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
        ) as sandbox:
            await sandbox.start()

    task = asyncio.create_task(run())
    while not e2b.sandboxes:
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.05)
    e2b.create_wait = False
    with pytest.raises(asyncio.CancelledError):
        await task

    assert e2b.sandboxes[0].killed


async def test_a_failed_start_that_no_caller_waited_for_is_tried_again(e2b: FakeE2B):
    e2b.create_wait = True
    e2b.create_fails = True

    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:
        caller = asyncio.create_task(sandbox.start())
        while not e2b.sandboxes:
            await asyncio.sleep(0.01)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        e2b.create_wait = False
        await asyncio.sleep(0.1)

        started = await sandbox.start()

    assert started is e2b.sandboxes[1]
    assert e2b.sandboxes[1].killed


async def test_a_sandbox_refuses_to_start_once_its_run_has_ended(e2b: FakeE2B):
    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:
        pass

    with pytest.raises(SandboxClosed):
        await sandbox.start()
    assert e2b.sandboxes == []


async def test_a_second_cancel_while_the_sandbox_stops_still_stops_and_logs_it(
    e2b: FakeE2B,
):
    e2b.kill_wait = True

    async def run() -> None:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
        ) as sandbox:
            await sandbox.start()
            await asyncio.Event().wait()

    with capture_logs() as logs:
        task = asyncio.create_task(run())
        while not e2b.sandboxes:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        while not e2b.killing.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        e2b.kill_wait = False
        async with asyncio.timeout(5):
            while not any(log["event"] == "sandbox stopped" for log in logs):
                await asyncio.sleep(0.01)

    assert e2b.sandboxes[0].killed


async def test_a_sandbox_e2b_cannot_stop_ends_the_run_quietly(e2b: FakeE2B):
    e2b.kill_fails = True

    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:
        await sandbox.start()

    assert len(e2b.sandboxes) == 1


@pytest.mark.parametrize(
    ("template", "fails", "seconds", "size"),
    [
        ("zumi-code", (), 0.2, (4, 2048)),
        ("zumi-code", ("info_fails",), 0.2, (2, 512)),
        ("zumi-lean", ("info_fails",), 0.2, (2, 4096)),
        ("zumi-code", ("kill_fails",), 1800, (4, 2048)),
    ],
    ids=["stopped", "size unknown", "Lean size unknown", "not stopped"],
)
async def test_a_sandbox_is_billed_from_its_start_to_its_stop(
    template: str,
    fails: tuple[str, ...],
    seconds: float,
    size: tuple[int, int],
    e2b: FakeE2B,
):
    for failure in fails:
        setattr(e2b, failure, True)
    billed: list[tuple[float, int, int]] = []

    async def bill(seconds: float, vcpus: int, memory_mb: int) -> None:
        billed.append((seconds, vcpus, memory_mb))

    with capture_logs() as logs:
        async with open_sandbox(
            SandboxSettings(), template, E2B_KEY, RUN_ID, bill
        ) as sandbox:
            await sandbox.start()
            await asyncio.sleep(0.2)

    [(ran, *billed_size)] = billed
    assert ran == pytest.approx(seconds, abs=0.15)
    assert tuple(billed_size) == size
    assert ("a sandbox's cost is an estimate" in [log["event"] for log in logs]) == (
        "info_fails" in fails
    )


async def test_a_sandbox_starts_and_stops_without_waiting_for_its_size(e2b: FakeE2B):
    e2b.info_wait = True

    async with open_sandbox(
        SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:
        async with asyncio.timeout(5):
            await sandbox.start()
        stopping = asyncio.create_task(sandbox.stop())
        async with asyncio.timeout(5):
            while not e2b.sandboxes[0].killed:
                await asyncio.sleep(0.01)
        e2b.info_wait = False
        await stopping


async def test_a_sandbox_never_started_is_not_billed(e2b: FakeE2B):
    async def bill(seconds: float, vcpus: int, memory_mb: int) -> None:
        pytest.fail("nothing ran")

    async with open_sandbox(SandboxSettings(), "zumi-code", E2B_KEY, RUN_ID, bill):
        pass


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_a_sandbox_costs_its_vcpus_and_memory_for_each_second(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    await save_sandbox(
        sessions, get_settings().spend, UUID(USER), RUN_ID, 100.0, 2, 512
    )

    with database.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT run_id, agent, tool, provider, failed, duration_ms, cost"
                " FROM run_tool_usage"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (RUN_ID, "sothoth", "sandbox", "e2b", False, 100_000, Decimal("0.003025"))
    ]


@pytest.mark.parametrize(
    ("internet", "blocked"),
    [(False, [ALL_TRAFFIC]), (True, PRIVATE_RANGES)],
)
async def test_a_sandbox_reaches_only_public_addresses_and_only_with_internet(
    internet: bool, blocked: list[str], e2b: FakeE2B
):
    settings = SandboxSettings(
        domain="e2b.homelab.example", timeout_s=120, internet=internet
    )

    async with open_sandbox(
        settings, "zumi-code", E2B_KEY, RUN_ID, unbilled
    ) as sandbox:
        await sandbox.start()

    assert e2b.sandboxes[0].created_with == {
        "template": "zumi-code",
        "timeout": 120,
        "metadata": {"run_id": str(RUN_ID)},
        "network": {
            "deny_out": blocked,
            "allow_public_traffic": False,
            "expose_localhost_ports": False,
        },
        "lifecycle": {"on_timeout": "kill"},
        "api_key": "e2b-team-key",
        "domain": "e2b.homelab.example",
    }


async def test_the_browser_runs_in_its_own_sandbox_driven_over_cdp_and_stops_with_it(
    e2b: FakeE2B,
):
    async with open_browser(
        E2BBrowser(
            browser=BrowserSandbox(transport="e2b"),
            sandbox=SandboxSettings(internet=True),
            api_key=E2B_KEY,
        ),
        RUN_ID,
        unbilled,
    ) as tools:
        names = {tool.name for tool in tools}
        navigate = next(tool for tool in tools if tool.name == "browser_navigate")
        opened = str(await navigate.ainvoke({"url": "https://example.com"}))
        assert not e2b.sandboxes[0].killed

    assert names == BROWSER_TOOLS
    assert "wss://127.0.0.1:9/devtools/browser/fake-browser" in opened
    [sandbox] = e2b.sandboxes
    assert sandbox.created_with["template"] == "zumi-browser"
    assert sandbox.created_with["metadata"] == {"run_id": str(RUN_ID)}
    assert sandbox.created_with["network"] == {
        "deny_out": PRIVATE_RANGES,
        "mask_request_host": "localhost:${PORT}",
        "expose_localhost_ports": True,
        "allow_public_traffic": False,
    }
    assert sandbox.killed


class FailingAfterTheTool(ScriptedChatModel):
    @override
    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        if self.requests:
            raise RuntimeError("model overloaded")
        return super()._generate(*args, **kwargs)


def _sandboxed_greeter(container: Container, model: ScriptedChatModel) -> Executable:
    """The greeter with a tool that runs a command in the run's sandbox"""

    @asynccontextmanager
    async def open_graph(run_id: UUID, *_: object) -> AsyncIterator[CompiledStateGraph]:
        async with open_sandbox(
            SandboxSettings(), "zumi-code", E2B_KEY, run_id, unbilled
        ) as sandbox:

            async def run_in_sandbox(command: str) -> str:
                """Runs a shell command in the run's sandbox"""
                return (await (await sandbox.backend()).aexecute(command)).output

            yield build_agent(
                Agent.load(GREETER, GPT),
                model=model,
                recursion_limit=15,
                tools=[StructuredTool.from_function(coroutine=run_in_sandbox)],
            ).copy(update={"checkpointer": container.checkpointer()})

    return Executable(
        name="greeter",
        model_provider="openai",
        thread_kinds=frozenset(ThreadKind),
        open_graph=open_graph,
    )


def _client(model: ScriptedChatModel) -> TestClient:
    container = Container()
    container.executables.override(
        providers.List(providers.Object(_sandboxed_greeter(container, model)))
    )
    return TestClient(create_app(container))


def _post_run(client: TestClient, realm: Realm, run_id: str) -> list[str]:
    """Runs a turn on the caller's general thread and returns its event types"""
    thread = client.post(
        "/threads", headers=realm.headers(), json={"kind": "general"}
    ).json()["id"]
    response = client.post(
        "/runs",
        headers=realm.headers(),
        json={
            "threadId": thread,
            "runId": run_id,
            "messages": [{"id": "m", "role": "user", "content": "Run it"}],
            "forwardedProps": {"dailyLimit": DAILY_LIMIT},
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
    database: Engine, realm: Realm, uses_sandbox: bool, e2b: FakeE2B
):
    replies = [_sandbox_call("python -V")] if uses_sandbox else []
    model = ScriptedChatModel(replies=[*replies, AIMessage("Done.")])

    run_id = str(uuid4())

    with _client(model) as client:
        events = _post_run(client, realm, run_id)

    assert '"RUN_FINISHED"' in events[-1]
    if uses_sandbox:
        [sandbox] = e2b.sandboxes
        assert sandbox.created_with["metadata"] == {"run_id": run_id}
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
    database: Engine, realm: Realm, e2b: FakeE2B
):
    with _client(FailingAfterTheTool(replies=[_sandbox_call("ls")])) as client:
        events = _post_run(client, realm, str(uuid4()))

    assert '"RUN_ERROR"' in events[-1]
    assert e2b.sandboxes[0].killed


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_run_cancelled_while_its_sandbox_runs_a_command_stops_it(
    database: Engine, realm: Realm, e2b: FakeE2B
):
    e2b.commands_wait = True
    run_id = str(uuid4())
    model = ScriptedChatModel(replies=[_sandbox_call("sleep 600"), AIMessage("Done.")])

    with _client(model) as client, ThreadPoolExecutor(1) as pool:
        streamed = pool.submit(_post_run, client, realm, run_id)
        assert e2b.commands_started.wait(10)
        cancelled = client.post(f"/runs/{run_id}/cancel", headers=realm.headers())
        events = streamed.result(10)

    assert cancelled.status_code == 202
    assert '"cancelled"' in events[-1]
    assert e2b.sandboxes[0].killed
