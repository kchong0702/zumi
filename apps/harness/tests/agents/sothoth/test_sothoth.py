import asyncio
import json
import re
import sys
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml
from e2b import ALL_TRAFFIC, AsyncSandbox
from fastapi.testclient import TestClient
from langchain.agents.middleware import ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth.tools import (
    BROWSER_TOOLS,
    animate_maths_tool,
    draw_plot_tool,
)
from src.app.app import create_app
from src.app.container.sothoth import open_sothoth
from src.clients.mcp import mcp_tool_error
from src.clients.sandbox_templates import LEAN_FILES
from src.core.config import (
    BrowserCommand,
    MathsSettings,
    McpSettings,
    VisualsSettings,
    get_settings,
)
from src.db import create_engine
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources import SourceReader
from tests.conftest import (
    DATABASE_URL,
    Realm,
    ScriptedChatModel,
    support_verdict,
    topic_tags,
)

WIKI_TOOLS = {
    "search_wiki",
    "read_file",
    "write_file",
    "edit_file",
    "plan_note",
    "write_section",
}

PLOT_NAMES = {"plt", "np", "animation"}
"""The names draw_plot's code runs with or sets"""


async def _unused() -> Any:
    raise AssertionError("the sandbox started")


def _schema_names(schema: Any) -> set[str]:
    """Every property name and constant in a JSON schema"""
    if isinstance(schema, list):
        return set().union(*map(_schema_names, schema))
    if not isinstance(schema, dict):
        return set()
    return (
        set(schema.get("properties", {}))
        | {
            value
            for value in [schema.get("const"), *schema.get("enum", [])]
            if isinstance(value, str)
        }
        | set().union(*map(_schema_names, schema.values()))
    )


def test_every_tool_the_prompts_name_is_one_sothoth_has_when_it_reads_them():
    agent = load_agents(get_settings().agents, get_settings().models)["sothoth"]
    included = set()
    drawing = {
        tool.name: tool
        for tool in (
            draw_plot_tool(_unused, Path(), VisualsSettings(), set()),
            animate_maths_tool(
                _unused, Path(), VisualsSettings(), MathsSettings(), set()
            ),
        )
    }

    for skill in agent.skills.glob("*/SKILL.md"):
        _, frontmatter, body = skill.read_text().split("---", 2)
        listed = set(
            yaml.safe_load(frontmatter)
            .get("metadata", {})
            .get("include_tools", "")
            .split()
        )
        assert set(re.findall(r"`(\w+)`", body)) <= BROWSER_TOOLS | listed | {
            "fetch_source",
            "reuse_source",
            "search_source",
            *WIKI_TOOLS,
            *(PLOT_NAMES if "draw_plot" in listed else set()),
            *_schema_names(
                [
                    drawing[name].tool_call_schema.model_json_schema()
                    for name in listed & set(drawing)
                ]
            ),
        }
        included |= listed

    assert set(re.findall(r"`(\w+)`", agent.system_prompt.read_text())) <= (
        BROWSER_TOOLS | {"fetch_source", "reuse_source", "search_source"}
    )
    assert included == {
        "web_search",
        "write_quiz",
        "mark_quiz",
        "declare_experiment",
        "run_experiment",
        "find_images",
        "save_image",
        "draw_diagram",
        "check_lean_proof",
        *drawing,
    }
    plotting = (
        Path(__file__).parents[3] / "sandbox" / "matplotlib_plot.py"
    ).read_text()
    assert all(f'"{name}"' in plotting for name in PLOT_NAMES)


def test_find_sources_quotes_the_error_an_mcp_call_that_fails_gives():
    agent = load_agents(get_settings().agents, get_settings().models)["sothoth"]
    failed = mcp_tool_error(
        RuntimeError("Client error '401 Unauthorized'"),
        ToolCallRequest(
            tool_call={"name": "web_search", "args": {}, "id": "call-1"},
            tool=None,
            state={},
            runtime=None,
        ),
    )

    assert (
        failed.removesuffix("Client error '401 Unauthorized'") + "…"
        in (agent.skills / "find-sources" / "SKILL.md").read_text()
    )


@tool
def web_search(query: str) -> str:
    """Stands in for the MCP server's web_search"""
    return "No results."


async def test_sothoth_gets_web_search_only_once_it_reads_find_sources():
    settings = get_settings()
    agent = load_agents(settings.agents, settings.models)["sothoth"]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"file_path": "/find-sources/SKILL.md"},
                        "id": "call-1",
                    }
                ],
            ),
            AIMessage("Ready to search."),
        ]
    )

    await build_agent(
        agent,
        skill_tools=[web_search],
        model=model,
        recursion_limit=agent.profile.recursion_limit,
    ).ainvoke({"messages": [HumanMessage("Find papers on GUI agents.")]})

    assert "find-sources" in model.requests[0][0].text
    assert "web_search" not in model.offered_tools[0]
    assert "web_search" in model.offered_tools[1]


@pytest.mark.postgres
def test_the_app_serves_sothoth_over_ag_ui(database: Engine, realm: Realm):
    with TestClient(create_app()) as client:
        response = client.post(
            "/runs", headers=realm.headers(), json={"messages": "hi"}
        )

    assert response.status_code == 422
    assert {error["loc"][-1] for error in response.json()["detail"]} >= {
        "threadId",
        "runId",
    }


PROOF = "import Mathlib\n\ntheorem two_add_two : 2 + 2 = 4 := by norm_num\n"

RUN_ID = uuid4()


@dataclass
class LeanSandbox:
    sandbox_id: str
    created_with: dict[str, object]
    all_stopping: asyncio.Barrier
    written: dict[str, str | bytes] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    killed: bool = False

    def __post_init__(self) -> None:
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(read=self._read, write=self._write)

    async def _run(self, command: str, **options: object) -> SimpleNamespace:
        """Answers lake build and the axiom listing as the Lean template does for
        PROOF"""
        self.ran.append(command)
        stdout = (
            json.dumps(
                [
                    {
                        "name": "two_add_two",
                        "theorem": True,
                        "statement": "@Eq Nat 4 4",
                        "declared_in_file": [],
                        "theorems_in_file": [],
                        "uses_lean": False,
                        "uses_string": False,
                        "axioms": ["propext"],
                    }
                ]
            )
            if "Axioms.lean" in command
            else "Build completed successfully."
        )
        return SimpleNamespace(stdout=stdout, stderr="", exit_code=0)

    async def _read(self, path: str, format: str) -> aclosing[AsyncIterator[bytes]]:
        async def chunks() -> AsyncIterator[bytes]:
            yield b"olean of "
            yield path.encode()

        return aclosing(chunks())

    async def _write(self, path: str, content: str | bytes) -> None:
        self.written[path] = content

    async def kill(self) -> None:
        """Stops only while every other sandbox of the run stops too"""
        async with asyncio.timeout(5):
            await self.all_stopping.wait()
        self.killed = True


async def _prove_in_sothoth(
    e2b_api_key: SecretStr | None, monkeypatch: pytest.MonkeyPatch
) -> tuple[ScriptedChatModel, list[LeanSandbox]]:
    """Runs sothoth reading prove-maths then checking PROOF, with E2B starting
    sandboxes that answer as the Lean template does"""
    sandboxes: list[LeanSandbox] = []
    all_stopping = asyncio.Barrier(2)

    async def create(**kwargs: object) -> LeanSandbox:
        sandboxes.append(LeanSandbox(f"sbx-{len(sandboxes)}", kwargs, all_stopping))
        return sandboxes[-1]

    monkeypatch.setattr(AsyncSandbox, "create", create)
    settings = get_settings()
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "read_file",
                        "args": {"file_path": "/prove-maths/SKILL.md"},
                        "id": "call-1",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "check_lean_proof",
                        "args": {"source": PROOF},
                        "id": "call-2",
                    }
                ],
            ),
            AIMessage("Proved in Lean."),
        ]
    )
    async with open_sothoth(
        RUN_ID,
        None,
        uuid4(),
        load_agents(settings.agents, settings.models)["sothoth"],
        model=lambda: model,
        summarization_model=lambda: model,
        model_router=list,
        model_middleware=list,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        checkpointer=InMemorySaver,
        browser=BrowserCommand(
            command=sys.executable,
            args=("-c", "from mcp.server.fastmcp import FastMCP; FastMCP('b').run()"),
        ),
        mcp=McpSettings(),
        sandbox=settings.sandbox.model_copy(update={"internet": True}),
        e2b_api_key=e2b_api_key,
        wiki=settings.wiki,
        merge_model=lambda: ScriptedChatModel(replies=[]),
        sessions=async_sessionmaker(create_engine(settings.database)),
        sources=settings.sources,
        gate=settings.completion_gate,
        note_model=lambda: pytest.fail("no page is noted"),
        writer_model=lambda: pytest.fail("no section is written"),
        support_model=lambda: ScriptedChatModel(
            replies=[support_verdict("not_a_claim")]
        ),
        memory=None,
        store=InMemoryStore,
        label_model=lambda: ScriptedChatModel(replies=[topic_tags()]),
        learner=settings.learner,
        mark_model=lambda: ScriptedChatModel(replies=[]),
        quiz=settings.quiz,
        crossref=settings.crossref,
        deep_research=settings.deep_research,
        quick_research=settings.quick_research,
        spend=settings.spend,
        grader=None,
        grader_model=lambda: ScriptedChatModel(replies=[]),
        experiments=settings.experiments,
        slots=ExperimentSlots(settings.experiments),
        diagrams=settings.diagrams,
        pictures=settings.pictures,
        visuals=settings.visuals,
        maths=settings.maths,
        refresh=settings.source_refresh,
    ) as graph:
        await graph.ainvoke(
            {"messages": [HumanMessage("Is 2 + 2 = 4?")]},
            {"configurable": {"thread_id": "thread-1"}},
        )
    return model, sandboxes


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_with_an_e2b_key_sothoth_checks_a_proof_in_its_runs_lean_sandbox_once_it_reads_prove_maths(
    database: Engine, monkeypatch: pytest.MonkeyPatch
):
    model, [builder, checker] = await _prove_in_sothoth(
        SecretStr("e2b-key"), monkeypatch
    )

    assert "prove-maths" in model.requests[0][0].text
    assert "check_lean_proof" not in model.offered_tools[0]
    assert "check_lean_proof" in model.offered_tools[1]
    assert model.requests[2][-1].text == (
        "Passed: lake build succeeded, Lean's kernel accepts the file, Lean reports no "
        "sorry, and every declaration depends on no axiom but propext, "
        "Classical.choice and Quot.sound. Lean proved these theorems, as it states "
        "them:\ntwo_add_two : @Eq Nat 4 4"
    )
    for sandbox in (builder, checker):
        assert sandbox.created_with["template"] == "zumi-lean"
        assert sandbox.created_with["metadata"] == {"run_id": str(RUN_ID)}
        assert sandbox.created_with["network"] == {
            "deny_out": [ALL_TRAFFIC],
            "expose_localhost_ports": False,
            "allow_public_traffic": False,
        }
        assert sandbox.killed
    assert builder.written == {"/opt/proof/Proof.lean": PROOF}
    assert builder.ran == ["/opt/lean/lake build Proof"]
    assert checker.written == {
        "/home/user/checked/Proof.olean": b"olean of /opt/proof/.lake/build/lib/lean/Proof.olean",
        "/home/user/checked/Axioms.lean": (LEAN_FILES / "Axioms.lean").read_text(),
    }
    assert [command.rsplit("/opt/lean/", 1)[-1] for command in checker.ran] == [
        "leanchecker Proof",
        "lean --run /home/user/checked/Axioms.lean 50000 20000 2>&1 | head -c 10000001",
    ]
    with database.connect() as connection:
        costs = connection.execute(
            text("SELECT run_id, tool, provider FROM run_tool_usage")
        ).all()
    assert [tuple(cost) for cost in costs] == [(RUN_ID, "sandbox", "e2b")] * 2


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_without_an_e2b_key_sothoth_is_never_offered_lean_and_closes_its_reader(
    database: Engine, monkeypatch: pytest.MonkeyPatch
):
    closed: list[SourceReader] = []

    async def aclose(self: SourceReader) -> None:
        closed.append(self)

    monkeypatch.setattr(SourceReader, "aclose", aclose)

    model, sandboxes = await _prove_in_sothoth(None, monkeypatch)

    assert all("check_lean_proof" not in offered for offered in model.offered_tools)
    assert sandboxes == []
    assert len(closed) == 1
