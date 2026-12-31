import subprocess
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import HumanInTheLoopMiddleware, TodoListMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.middlewares import ForceToolCallMiddleware, ForceToolContext
from src.agents.sothoth.middlewares.deep_research import (
    DeepResearchMiddleware,
    UnsavedPage,
    discarded,
    todos_prompt,
)
from src.agents.sothoth.middlewares.sources_middleware import without_source_list
from src.agents.sothoth.tools import fetch_source_tool
from src.app.agui.events import NOT_FINISHED, _turn_down
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    WikiSettings,
    get_settings,
)
from src.core.wiki import WIKI_PERMISSIONS
from src.infrastructure.wiki import Checkout, Unsaved, WikiFailed, unsaved_page
from tests.agents.sothoth.test_citation_checks import (
    CONTAINERS,
    FETCH_PODS,
    Support,
)
from tests.agents.sothoth.test_sources import _call, _reader, _wrapped
from tests.agents.sothoth.test_unverified_notice import _no_results
from tests.conftest import DATABASE_URL, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

QUESTION = "What does a pod run?"
PLAN = {
    "sub_questions": ["What does a pod run?", "Who wrote the first pod?"],
    "note": "kubernetes/pods.md",
}
WRITE_PLAN = _call("write_research_plan", "call-plan", **PLAN)
TICKED = _call(
    "write_todos",
    "call-todos",
    todos=[
        {"content": PLAN["sub_questions"][0], "status": "completed"},
        {"content": PLAN["sub_questions"][1], "status": "completed"},
    ],
)
CONFIG = {"configurable": {"thread_id": "t"}, "recursion_limit": 100}
CONTEXT = ForceToolContext(force_tool="write_research_plan")


async def _kept(page: str) -> Unsaved | None:
    return None


def _graph(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    model: ScriptedChatModel,
    support: Support,
    unsaved: UnsavedPage | None = _kept,
) -> CompiledStateGraph:
    settings = get_settings()
    reader = _reader(sessions, run_id, wiki)
    return _wrapped(
        build_agent(
            load_agents(settings.agents, settings.models)["sothoth"],
            model=model,
            recursion_limit=load_agents(settings.agents, settings.models)[
                "sothoth"
            ].profile.recursion_limit,
            tools=[fetch_source_tool(reader, 2000, 100)],
            middleware=[
                HumanInTheLoopMiddleware(
                    {
                        "write_research_plan": {
                            "allowed_decisions": ["approve", "edit", "reject"]
                        }
                    },
                    interrupt_mode="per_call",
                ),
                TodoListMiddleware(system_prompt=todos_prompt()),
                DeepResearchMiddleware(DeepResearchSettings(), unsaved),
                ForceToolCallMiddleware(),
            ],
            routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
            permissions=WIKI_PERMISSIONS,
            context_schema=ForceToolContext,
        ),
        sessions,
        run_id,
        wiki,
        reader,
        gate=CompletionGateSettings(max_repairs=1),
        support=support,
        results=_no_results,
    )


async def _step(
    graph: CompiledStateGraph, given: dict[str, Any] | Command
) -> dict[str, Any]:
    """The graph's state after it ran given"""
    await graph.ainvoke(given, CONFIG, context=CONTEXT)
    return (await graph.aget_state(CONFIG)).values


async def _planned(graph: CompiledStateGraph) -> list[dict[str, Any]]:
    """Asks the question in deep research, returning the plans that wait for the
    user"""
    await _step(graph, {"messages": [HumanMessage(QUESTION)], "deep_research": True})
    return [
        interrupt.value["args"]
        for interrupt in (await graph.aget_state(CONFIG)).interrupts
        if interrupt.value["name"] == "write_research_plan"
    ]


def _edited(args: dict[str, Any]) -> Command:
    return Command(
        resume={
            "type": "edit",
            "edited_action": {"name": "write_research_plan", "args": args},
        }
    )


def _refusal(model: ScriptedChatModel) -> ToolMessage:
    return next(
        m
        for m in model.requests[-1]
        if isinstance(m, ToolMessage) and m.name == "write_research_plan"
    )


async def test_deep_research_plans_first_and_ticks_off_the_plan_as_its_todos(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, TICKED, AIMessage(CONTAINERS)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    proposed = await _planned(graph)
    started = (await graph.aget_state(CONFIG)).values
    state = await _step(graph, Command(resume={"type": "approve"}))

    assert proposed == [PLAN]
    assert started.get("todos") is None
    assert model.tool_choices[0] == "write_research_plan"
    assert {"write_research_plan", "write_todos"} <= model.offered_tools[0]
    assert model.tool_choices[1] is None
    assert "write_research_plan" not in model.offered_tools[1]
    assert "The user asked for deep research" in model.requests[0][0].text
    assert "plan's note at /wiki/kubernetes/pods.md" in model.requests[1][0].text
    assert state["research_plan"] == PLAN
    assert state["todos"] == TICKED.tool_calls[0]["args"]["todos"]
    assert without_source_list(state["messages"][-1].text) == CONTAINERS


async def test_a_started_plan_becomes_the_todos(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state = await _step(graph, Command(resume={"type": "approve"}))

    assert state["todos"] == [
        {"content": question, "status": "pending"} for question in PLAN["sub_questions"]
    ]


async def test_the_research_runs_the_plan_as_the_user_edited_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    edited = {"sub_questions": ["What does a pod run?"], "note": "k8s/pods.md"}
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state = await _step(graph, _edited(edited))

    assert state["research_plan"] == edited
    assert [todo["content"] for todo in state["todos"]] == edited["sub_questions"]


async def test_research_without_the_wiki_is_told_of_no_note(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=None)

    await _planned(graph)
    await _step(graph, Command(resume={"type": "approve"}))

    assert "plan's note" not in model.requests[1][0].text


def test_the_plan_tool_takes_at_most_max_subagents_sub_questions():
    middleware = DeepResearchMiddleware(DeepResearchSettings(max_subagents=4), _kept)

    schema = middleware.tools[0].tool_call_schema.model_json_schema()

    assert schema["properties"]["sub_questions"]["maxItems"] == 4
    assert schema["properties"]["sub_questions"]["minItems"] == 1


@pytest.mark.parametrize(
    ("args", "refusal"),
    [
        ({**PLAN, "sub_questions": [f"Part {n}?" for n in range(6)]}, "at most 5"),
        ({**PLAN, "sub_questions": []}, "at least 1"),
        *(
            ({**PLAN, "note": note}, "The note must be a markdown page's path")
            for note in [
                "/wiki/pods.md",
                "pods",
                "sources/pods.md",
                "Sources/pods.md",
                "SOURCES/a.md",
                ".obsidian/pods.md",
                "k8s/.pods.md",
                "k8s/../pods.md",
                "k8s//a.md",
                "./pods.md",
                "pods\x00.md",
                "k8s\n/pods.md",
                "k8s/pods\x7f.md",
            ]
        ),
    ],
)
async def test_a_plan_the_tool_refuses_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    args: dict[str, Any],
    refusal: str,
):
    model = ScriptedChatModel(
        replies=[_call("write_research_plan", "call-bad", **args), WRITE_PLAN]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state = await _step(graph, Command(resume={"type": "approve"}))

    refused = _refusal(model)
    assert refused.status == "error"
    assert refusal in refused.text
    assert state.get("research_plan") is None
    assert [
        interrupt.value["name"]
        for interrupt in (await graph.aget_state(CONFIG)).interrupts
    ] == ["write_research_plan"]


def _ignoring(wiki: Path, pattern: str) -> UnsavedPage:
    """unsaved_page on wiki made a git repo whose .gitignore holds pattern"""
    subprocess.run(["git", "init", "--quiet", str(wiki)], check=True)
    (wiki / ".gitignore").write_text(f"{pattern}\n")
    return partial(
        unsaved_page,
        Checkout(path=wiki, index=wiki / "index.sqlite", base=None),
        WikiSettings(dir=wiki / "runs"),
    )


async def test_a_note_the_wikis_gitignore_leaves_out_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    ignored = _ignoring(tmp_path, "drafts/")
    model = ScriptedChatModel(replies=[WRITE_PLAN, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    await _planned(graph)
    state = await _step(graph, _edited({**PLAN, "note": "drafts/pods.md"}))

    refused = _refusal(model)
    assert refused.status == "error"
    assert "leaves drafts/pods.md out" in refused.text
    assert state.get("research_plan") is None


@pytest.mark.parametrize("note", [":(glob)k8s/pods.md", ":(top)drafts/pods.md"])
async def test_a_note_named_like_a_git_pathspec_is_checked_as_written(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path, note: str
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    ignored = _ignoring(tmp_path, "drafts/")
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    await _planned(graph)
    state = await _step(graph, _edited({**PLAN, "note": note}))

    assert state["research_plan"] == {**PLAN, "note": note}


@pytest.mark.parametrize(
    ("blocker", "kind"), [("kubernetes", "file"), ("kubernetes/pods.md", "folder")]
)
async def test_a_note_the_checkout_has_no_room_for_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    blocker: str,
    kind: str,
):
    ignored = _ignoring(tmp_path, "drafts/")
    if kind == "file":
        (tmp_path / blocker).write_text("A file, not a folder.\n")
    else:
        (tmp_path / blocker).mkdir(parents=True)
    model = ScriptedChatModel(replies=[WRITE_PLAN, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    await _planned(graph)
    state = await _step(graph, Command(resume={"type": "approve"}))

    refused = _refusal(model)
    assert refused.status == "error"
    assert f"a {kind} stands at {blocker}" in refused.text
    assert state.get("research_plan") is None


async def test_a_note_the_wiki_cant_check_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    async def failing(page: str) -> Unsaved | None:
        raise WikiFailed("A git command on the wiki failed")

    model = ScriptedChatModel(replies=[WRITE_PLAN, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=failing)

    await _planned(graph)
    await _step(graph, Command(resume={"type": "approve"}))

    assert "couldn't check kubernetes/pods.md" in _refusal(model).text


async def test_a_discarded_plan_ends_the_research_with_nothing_researched(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    support = Support()
    graph = _graph(sessions, run_id, tmp_path, model, support)

    await _planned(graph)
    state = await _step(graph, Command(resume={"type": "reject"}))

    assert state["messages"][-1].text == discarded()
    assert len(model.requests) == 1
    assert state.get("research_plan") is None
    assert support.asked == []


async def test_a_message_while_the_plan_waits_turns_it_down_and_is_answered(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage("Pods run containers.")])
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    await _turn_down(graph, CONFIG)
    state = await _step(graph, {"messages": [HumanMessage("Just say it briefly.")]})

    assert not (await graph.aget_state(CONFIG)).interrupts
    assert [type(m).__name__ for m in model.requests[1]][-3:] == [
        "AIMessage",
        "ToolMessage",
        "HumanMessage",
    ]
    assert model.requests[1][-2].text == NOT_FINISHED
    assert model.requests[1][-1].text.endswith("Just say it briefly.")
    assert without_source_list(state["messages"][-1].text) == "Pods run containers."
