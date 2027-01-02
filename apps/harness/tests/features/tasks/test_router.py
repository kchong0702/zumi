import hashlib
from collections.abc import Awaitable, Callable
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from ag_ui.core import FileSource, ImagePart, TextInputContent
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph_sdk.client import LangGraphClient
from sqlalchemy import Engine
from z0_guardrail import AGENT_TRUST, Origin

from src.core.config import get_settings
from src.features.runs.schemas import RunInputWrite
from src.infrastructure.sources.urls import links
from tests.conftest import DAILY_LIMIT, DATABASE_URL, Realm, ScriptedChatModel
from tests.features.conftest import _app, _ended, _run, _thread

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SHA = hashlib.sha256(b"a picture").hexdigest()

PICTURE = ImagePart(
    source=FileSource(type="file", value=SHA, provider="zumi", mime_type="image/png"),
    metadata={"filename": "chart.png"},
)

TYPED = "Look at this chart from https://example.com/charts"

TASK = f"What does asset:{SHA} show?"


def _sdk[T](
    client: TestClient,
    headers: dict[str, str],
    calls: Callable[[LangGraphClient], Awaitable[T]],
) -> T:
    """What calls returns, given the langgraph_sdk client deepagents uses, sending
    headers to the app's task endpoints"""

    async def call() -> T:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(client.app),
            base_url="http://harness/tasks",
            headers=headers,
        ) as http:
            return await calls(LangGraphClient(http))

    return client.portal.call(call)


def _task(client: TestClient, realm: Realm, parent: str) -> str:
    """A new task thread of the caller's thread parent"""
    response = client.post(
        "/tasks/threads",
        headers=realm.headers(scope="tasks"),
        json={
            "metadata": {"subagent_name": "research-agent", "parent_thread_id": parent}
        },
    )
    assert response.status_code == 200
    return response.json()["thread_id"]


def test_the_calls_deepagents_makes_get_the_agent_protocol_shapes(
    database: Engine, realm: Realm
):
    greeter = ScriptedChatModel(replies=[AIMessage("Nice chart.")])

    with TestClient(_app(greeter)) as client:
        parent = _thread(client, realm)
        _run(
            client,
            realm,
            [
                {"type": "text", "text": TYPED},
                PICTURE.model_dump(mode="json", by_alias=True, exclude_none=True),
            ],
            thread=parent,
        )

        async def calls(sdk: LangGraphClient) -> dict[str, Any]:
            thread = await sdk.threads.create(
                metadata={"subagent_name": "research-agent", "parent_thread_id": parent}
            )
            run = await sdk.runs.create(
                thread_id=thread["thread_id"],
                assistant_id="sothoth",
                input={"messages": [{"role": "user", "content": TASK}]},
                config={"configurable": {"deepagents_parent": {"thread_id": parent}}},
            )
            return {
                "thread": thread,
                "run": run,
                "got": await sdk.runs.get(thread["thread_id"], run["run_id"]),
                "listed": await sdk.runs.list(thread["thread_id"], limit=1),
                "found": await sdk.threads.search(
                    ids=[thread["thread_id"]],
                    limit=1,
                    select=["thread_id", "status", "interrupts"],
                    extract={"last_message": "values.messages[-1]"},
                ),
                "read": await sdk.threads.get(thread["thread_id"]),
                "cancelled": await sdk.runs.cancel(thread["thread_id"], run["run_id"]),
                "after": await sdk.runs.get(thread["thread_id"], run["run_id"]),
            }

        made = _sdk(
            client,
            {**realm.headers(scope="openid tasks"), "Run-Id": str(uuid4())},
            calls,
        )
        runtime = cast(FastAPI, client.app).state.runner.runtime
        written = RunInputWrite.model_validate_json(
            client.portal.call(runtime.runs.get_input, UUID(made["run"]["run_id"]))
        )

    thread, run = made["thread"], made["run"]
    assert thread == {
        "thread_id": thread["thread_id"],
        "created_at": thread["created_at"],
        "updated_at": thread["updated_at"],
        "metadata": {"parent_thread_id": parent},
        "status": "idle",
        "values": {"messages": []},
        "interrupts": {},
    }
    assert run == {
        "run_id": run["run_id"],
        "thread_id": thread["thread_id"],
        "assistant_id": "sothoth",
        "created_at": run["created_at"],
        "updated_at": run["updated_at"],
        "status": "pending",
        "metadata": {},
        "multitask_strategy": "reject",
    }
    assert made["got"] == run
    assert made["listed"] == [run]
    assert made["found"] == [made["read"]]
    assert made["read"] == {**thread, "status": "busy"}
    assert made["cancelled"] is None
    assert made["after"]["status"] == "interrupted"
    assert written.client_id == "harness"
    assert written.turn.messages[0].content == [TextInputContent(text=TASK), PICTURE]
    assert written.turn.forwarded_props == {
        "deep_research": True,
        "pasted_links": sorted(links(TYPED)),
        "approvals": "auto",
        "follow_up": "queue",
        "capabilities_off": [],
        "always_allowed_tools": [],
        "daily_limit": DAILY_LIMIT,
    }


def test_a_zumi_run_that_starts_its_task_again_gets_the_run_it_started(
    database: Engine, realm: Realm
):
    with TestClient(_app(ScriptedChatModel(replies=[AIMessage("Done.")]))) as client:
        parent = _thread(client, realm)
        first_task, retried_task, later_task = (
            _task(client, realm, parent) for _ in "abc"
        )
        zumi_run = str(uuid4())

        def start(task: str, run_id: str) -> httpx.Response:
            return client.post(
                f"/tasks/threads/{task}/runs",
                headers={**realm.headers(scope="tasks"), "Run-Id": run_id},
                json={
                    "assistant_id": "sothoth",
                    "input": {"messages": [{"role": "user", "content": TASK}]},
                },
            )

        first = start(first_task, zumi_run).json()
        again = start(first_task, zumi_run).json()
        retried = start(retried_task, zumi_run).json()
        later = start(later_task, str(uuid4())).json()
        unnamed = client.post(
            f"/tasks/threads/{later_task}/runs",
            headers=realm.headers(scope="tasks"),
            json={
                "assistant_id": "sothoth",
                "input": {"messages": [{"role": "user", "content": TASK}]},
            },
        )

    assert again == first
    assert (retried["run_id"], retried["thread_id"]) == (
        first["run_id"],
        first_task,
    )
    assert later["run_id"] != first["run_id"]
    assert later["thread_id"] == later_task
    assert unnamed.status_code == 422


@pytest.mark.parametrize(
    ("claims", "status"),
    [
        ({"aud": ["zumi-mcp"], "scope": "tasks"}, 401),
        ({"scope": "openid search"}, 403),
        ({"sub": str(uuid4()), "scope": "tasks"}, 404),
    ],
    ids=["wrong audience", "no tasks scope", "another user"],
)
def test_only_a_tasks_token_of_the_threads_user_reads_it(
    database: Engine, realm: Realm, claims: dict[str, object], status: int
):
    with TestClient(_app(ScriptedChatModel(replies=[]))) as client:
        task = _task(client, realm, _thread(client, realm))
        thread = client.get(f"/tasks/threads/{task}", headers=realm.headers(**claims))
        runs = client.get(
            f"/tasks/threads/{task}/runs", headers=realm.headers(**claims)
        )

    assert (thread.status_code, runs.status_code) == (status, status)


def test_a_task_threads_report_is_untrusted_and_cut_to_max_report_chars(
    database: Engine, realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ZUMI_HARNESS_DEEP_RESEARCH__MAX_REPORT_CHARS", "20")
    get_settings.cache_clear()
    report = "Ada Lovelace wrote the first program in 1843."
    greeter = ScriptedChatModel(replies=[AIMessage(report)])

    with TestClient(_app(greeter)) as client:
        task = _task(client, realm, _thread(client, realm))
        events = _run(client, realm, "Who wrote the first program?", thread=task)
        _ended(client, realm, str(events[0]["runId"]))
        read = client.get(
            f"/tasks/threads/{task}", headers=realm.headers(scope="tasks")
        ).json()

    assert read["status"] == "idle"
    assert read["values"] == {
        "messages": [
            {
                "type": "ai",
                "content": f"{AGENT_TRUST.wrap_untrusted('result', report[:20], Origin.AI)}\nThe report is longer "
                "than 20 characters, so only its start is shown. The user can read it "
                "whole on the task's own thread.",
            }
        ]
    }
