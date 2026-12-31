import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractAsyncContextManager, nullcontext
from functools import partial
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
from agent_runtime.langgraph import SteerMiddleware
from dependency_injector import providers
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.tools import StructuredTool, ToolException, tool
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from src.agents import Agent, build_agent
from src.app.agui import Executable, steered_messages
from src.app.app import create_app
from src.app.container import Container
from src.core.config import AgentSettings, ModelSettings
from src.features.approvals.shown import Shown, dump_shown
from src.features.threads.enums import ThreadKind
from tests.conftest import DAILY_LIMIT, Realm, ScriptedChatModel, unstamped

GREETER = AgentSettings(
    name="greeter",
    path=Path(__file__).parents[1] / "agents/fixtures/greeter/profile.yaml",
    model="gpt-6-luna",
)
GPT = ModelSettings(family="openai", provider="openai")


RUN_1 = "00000000-0000-4000-8000-000000000001"


RUN_2 = "00000000-0000-4000-8000-000000000002"


RUN_3 = "00000000-0000-4000-8000-000000000003"


Event = dict[str, object]


OpenGraph = Callable[
    [CompiledStateGraph], AbstractAsyncContextManager[CompiledStateGraph]
]


REGISTRY_CALLED = threading.Event()
"""Set once wait_for_registry starts waiting"""


REGISTRY_ANSWERS = threading.Event()
"""Lets wait_for_registry answer"""


CONNECTION_DROPPED = threading.Event()
"""Set once look_up_after_a_drop failed"""


@tool(response_format="content_and_artifact")
def look_up_name(person: str) -> tuple[str, dict[str, object]]:
    """Looks up a person's first name, naming the registry as its provider the way an
    MCP tool's structured content does"""
    return "Ada", {"structured_content": {"provider": "registry"}}


@tool
async def look_up_slowly(person: str) -> str:
    """Looks up a person's name slowly"""
    await asyncio.sleep(0.5)
    return "Ada"


@tool
async def wait_for_registry(person: str) -> str:
    """Looks up a person's name once the registry answers"""
    REGISTRY_CALLED.set()
    while not REGISTRY_ANSWERS.is_set():
        await asyncio.sleep(0.01)
    return "Ada"


@tool
def look_up_after_a_drop(person: str) -> str:
    """Looks up a person's name, failing the first time as a dropped database
    connection does"""
    if not CONNECTION_DROPPED.is_set():
        CONNECTION_DROPPED.set()
        raise OperationalError("SELECT", {}, ConnectionError("the connection dropped"))
    return "Ada"


@tool
def ask_before_greeting(person: str) -> str:
    """Greets a person once the user said yes"""
    return f"Greeted {person}"


def _no_title(person: str) -> str:
    raise ToolException("No title on record")


look_up_title = StructuredTool.from_function(
    _no_title,
    name="look_up_title",
    description="Looks up a person's title",
    handle_tool_error=True,
)


@tool
def write_quiz(question: str, correct: str) -> str:
    """Saves a quiz question with its correct answer"""
    return "Quiz 1 is ready: what is the capital of France?"


@tool
def look_up_age(person: str) -> str:
    """Looks up a person's age"""
    raise RuntimeError("Registry is down")


@tool
def look_up_address(person: str) -> str:
    """Looks up a person's address"""
    raise TimeoutError("Registry took too long")


def _served(
    container: Container,
    name: str,
    model: ScriptedChatModel,
    open_graph: OpenGraph,
    kinds: frozenset[ThreadKind] = frozenset(ThreadKind),
) -> Executable:
    return Executable(
        name=name,
        model_provider="openai",
        thread_kinds=kinds,
        open_graph=lambda *_: open_graph(
            build_agent(
                Agent.load(GREETER, GPT),
                model=model,
                recursion_limit=25,
                tools=(
                    look_up_name,
                    look_up_title,
                    look_up_age,
                    look_up_address,
                    look_up_slowly,
                    wait_for_registry,
                    look_up_after_a_drop,
                    write_quiz,
                    ask_before_greeting,
                ),
                middleware=[
                    SteerMiddleware(steered_messages),
                    HumanInTheLoopMiddleware(
                        {
                            "ask_before_greeting": {
                                "allowed_decisions": ["approve", "edit", "reject"],
                                "description": dump_shown(Shown(None, "Greet them?")),
                            }
                        },
                        interrupt_mode="per_call",
                    ),
                ],
            ).copy(update={"checkpointer": container.checkpointer()})
        ),
    )


def _app(model: ScriptedChatModel, open_graph: OpenGraph = nullcontext) -> FastAPI:
    container = Container()
    container.executables.override(
        providers.List(
            providers.Object(_served(container, "greeter", model, open_graph))
        )
    )
    return create_app(container)


def _sse(lines: Iterable[str]) -> Iterator[tuple[int | None, Event]]:
    """The id, none when it has no id line, and AG-UI event of each SSE event in
    lines, as its lines arrive"""
    fields: dict[str, str] = {}
    for line in lines:
        if line and not line.startswith(":"):
            key, value = line.split(": ", 1)
            fields[key] = value
        elif not line and fields:
            yield (
                int(fields["id"]) if "id" in fields else None,
                json.loads(fields["data"]),
            )
            fields = {}


def _events(response: httpx.Response) -> list[tuple[int | None, Event]]:
    """The id, none when it has no id line, and AG-UI event of each SSE event in the
    response"""
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return list(_sse(response.text.splitlines()))


def _open(
    client: httpx.Client,
    realm: Realm,
    kind: str = "general",
    subject: str | None = None,
    **claims: object,
) -> httpx.Response:
    """Asks for the caller's thread of kind, on subject when given"""
    return client.post(
        "/threads",
        headers=realm.headers(**claims),
        json={"kind": kind} if subject is None else {"kind": kind, "subject": subject},
    )


def _thread(
    client: httpx.Client,
    realm: Realm,
    kind: str = "general",
    subject: str | None = None,
    **claims: object,
) -> str:
    """The id of the caller's thread of kind, on subject when given"""
    response = _open(client, realm, kind, subject, **claims)
    assert response.status_code == 200
    return response.json()["id"]


def _body(thread: str, run_id: str, text: str = "Greet Lovelace") -> dict[str, object]:
    """A RunAgentInput body asking for the run on the thread with the user's text"""
    return {
        "threadId": thread,
        "runId": run_id,
        "messages": [{"id": "m", "role": "user", "content": text}],
        "forwardedProps": {"dailyLimit": DAILY_LIMIT},
    }


def _run(
    client: TestClient,
    realm: Realm,
    text: str,
    run_id: str = "",
    thread: str = "",
    **claims: object,
) -> list[Event]:
    """Runs text on the thread, the caller's general thread unless given"""
    response = client.post(
        "/runs",
        headers=realm.headers(**claims),
        json=_body(
            thread or _thread(client, realm, **claims),
            run_id or str(uuid4()),
            text,
        ),
    )
    return [event for _, event in _events(response)]


def _ended(client: TestClient, realm: Realm, run_id: str, **claims: object) -> Event:
    """The run once the harness handled its end"""
    deadline = time.monotonic() + 10
    while (
        run := client.get(f"/runs/{run_id}", headers=realm.headers(**claims)).json()
    )["finishedAt"] is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return run


def _text(events: list[Event]) -> str:
    return "".join(
        str(e["delta"]) for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"
    )


def _human(model: ScriptedChatModel, request: int) -> list[str]:
    return [unstamped(m.text) for m in model.requests[request] if m.type == "human"]


def _rows(database: Engine, query: str, **params: object) -> list[dict[str, object]]:
    with database.connect() as connection:
        return [dict(row._mapping) for row in connection.execute(text(query), params)]


def _runs(client: TestClient, database: Engine) -> list[dict[str, object]]:
    """Each run's client and the agent runtime's status of it, oldest first"""
    runtime = cast(FastAPI, client.app).state.runner.runtime
    statuses = {
        run.run_id: run.status.value
        for run in client.portal.call(partial(runtime.runs.list, page_size=1000)).runs
    }
    return [
        {"client_id": row["client_id"], "status": statuses[row["id"]]}
        for row in _rows(database, "SELECT id, client_id FROM runs ORDER BY created_at")
    ]
