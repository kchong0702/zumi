import subprocess
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth.checks.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.errors import PlansRefused
from src.agents.sothoth.middlewares.deep_research import (
    DeepResearchMiddleware,
    UnsavedPage,
    discarded,
)
from src.agents.sothoth.middlewares.sources_middleware import (
    CitedReadsMiddleware,
    SourcesMiddleware,
)
from src.agents.sothoth.tools import fetch_source_tool
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    WikiSettings,
    get_settings,
)
from src.core.wiki import WIKI_PERMISSIONS
from src.infrastructure.wiki import Checkout, Unsaved, WikiFailed, unsaved_page
from tests.agents.sothoth.test_completion_gate import (
    CONTAINERS,
    FETCH_PODS,
    PODS,
    Crossref,
    Support,
)
from tests.agents.sothoth.test_sources import _call, _reader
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
MARK_FIRST = _call(
    "mark_sub_question",
    "call-mark-1",
    number=1,
    status="answered",
    citation=f"[{PODS}:2]",
)
MARK_SECOND = _call("mark_sub_question", "call-mark-2", number=2, status="not_found")
CONFIG = {"configurable": {"thread_id": "t"}, "recursion_limit": 100}
NOT_FOUND = "Couldn't verify: ` Sub-question 2: Who wrote the first pod? `\n\n"


async def _kept(page: str) -> Unsaved | None:
    return None


def _graph(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    model: ScriptedChatModel,
    support: Support,
    rounds: int = 3,
    unsaved: UnsavedPage | None = _kept,
    refusals: int = 3,
) -> CompiledStateGraph:
    settings = get_settings()
    reader = _reader(sessions, run_id, wiki)
    return build_agent(
        load_agents(settings.agents, settings.models)["sothoth"],
        model=model,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        tools=[fetch_source_tool(reader, 2000, 100)],
        middleware=[
            CitedReadsMiddleware(reader),
            HumanInTheLoopMiddleware(
                {
                    "write_research_plan": {
                        "allowed_decisions": ["approve", "edit", "reject"]
                    }
                },
                interrupt_mode="per_call",
            ),
            SourcesMiddleware(reader),
            CompletionGateMiddleware(
                reader,
                support,
                Crossref(),
                _no_results,
                CompletionGateSettings(max_repairs=1),
                None,
            ),
            DeepResearchMiddleware(
                DeepResearchSettings(max_rounds=rounds, max_plan_refusals=refusals),
                unsaved,
            ),
        ],
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    ).copy(update={"checkpointer": InMemorySaver()})


async def _step(
    graph: CompiledStateGraph, given: dict[str, Any] | Command
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The graph's state after it ran given, and the deep_research_progress events it
    sent"""
    progress = [
        event["data"]
        async for event in graph.astream_events(given, CONFIG, version="v2")
        if event["event"] == "on_custom_event"
        and event["name"] == "deep_research_progress"
    ]
    return (await graph.aget_state(CONFIG)).values, progress


async def _planned(graph: CompiledStateGraph) -> list[dict[str, Any]]:
    """Asks the question in deep research, returning the progress it sent before it
    stopped for the plan"""
    _, progress = await _step(
        graph, {"messages": [HumanMessage(QUESTION)], "deep_research": True}
    )
    interrupts = (await graph.aget_state(CONFIG)).interrupts
    assert [interrupt.value["name"] for interrupt in interrupts] == [
        "write_research_plan"
    ]
    return progress


def _steps(*statuses: str) -> list[dict[str, str]]:
    return [
        {"question": question, "status": status}
        for question, status in zip(PLAN["sub_questions"], statuses, strict=True)
    ]


async def test_deep_research_plans_first_and_researches_once_the_user_starts_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            MARK_SECOND,
            AIMessage(CONTAINERS),
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    proposed = await _planned(graph)
    state, progress = await _step(graph, Command(resume={"type": "approve"}))

    assert model.offered_tools[0] == {"write_research_plan"}
    assert "write_research_plan" not in model.offered_tools[1]
    assert "mark_sub_question" in model.offered_tools[1]
    assert "The user asked for deep research" in model.requests[0][0].text
    assert proposed == [
        {
            "round": 0,
            "maxRounds": 3,
            "note": PLAN["note"],
            "steps": _steps("open", "open"),
        }
    ]
    assert [event["steps"] for event in progress] == [
        _steps("open", "open"),
        _steps("open", "open"),
        _steps("answered", "open"),
        _steps("answered", "not_found"),
    ]
    assert {event["round"] for event in progress} == {1}
    assert state["research_plan"] == PLAN
    assert state["plan_marks"] == {
        "1": {"status": "answered", "citation": f"[{PODS}:2]"},
        "2": {"status": "not_found", "citation": None},
    }
    assert state["messages"][-1].text == NOT_FOUND + CONTAINERS
    assert [round_["outcome"] for round_ in state["completion_gate"]] == ["unverified"]


async def test_the_research_runs_the_plan_as_the_user_edited_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    edited = {"sub_questions": ["What does a pod run?"], "note": "k8s/pods.md"}
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, AIMessage(CONTAINERS)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state, progress = await _step(
        graph,
        Command(
            resume={
                "type": "edit",
                "edited_action": {"name": "write_research_plan", "args": edited},
            }
        ),
    )

    assert state["research_plan"] == edited
    assert progress[0]["note"] == "k8s/pods.md"
    assert state["messages"][-1].text == CONTAINERS


async def test_research_without_the_wiki_shows_and_writes_no_note(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, MARK_SECOND, AIMessage(CONTAINERS)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=None)

    proposed = await _planned(graph)
    _, progress = await _step(graph, Command(resume={"type": "approve"}))

    assert [event["note"] for event in proposed] == [PLAN["note"]]
    assert {event["note"] for event in progress} == {None}
    assert "plan's note" not in model.requests[1][0].text


@pytest.mark.parametrize(
    "note",
    [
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
    ],
)
async def test_a_plan_whose_note_is_no_page_path_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path, note: str
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state, _ = await _step(
        graph,
        Command(
            resume={
                "type": "edit",
                "edited_action": {
                    "name": "write_research_plan",
                    "args": {**PLAN, "note": note},
                },
            }
        ),
    )

    refused = next(m for m in model.requests[1] if isinstance(m, ToolMessage))
    assert refused.status == "error"
    assert "The note must be a markdown page's path" in refused.text
    assert state.get("research_plan") is None
    assert [
        interrupt.value["name"]
        for interrupt in (await graph.aget_state(CONFIG)).interrupts
    ] == ["write_research_plan"]


async def test_a_proposed_plan_whose_note_is_no_page_path_never_reaches_the_user(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_research_plan", "call-bad", **{**PLAN, "note": "sources/a.md"}
            ),
            WRITE_PLAN,
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    proposed = await _planned(graph)

    refused = next(m for m in model.requests[1] if isinstance(m, ToolMessage))
    assert refused.status == "error"
    assert refused.text.startswith("note: ")
    assert "The note must be a markdown page's path" in refused.text
    assert [event["note"] for event in proposed] == [PLAN["note"]]
    assert [
        interrupt.value["args"]["note"]
        for interrupt in (await graph.aget_state(CONFIG)).interrupts
    ] == [PLAN["note"]]


@pytest.mark.parametrize("bad_first", [True, False])
async def test_plans_proposed_together_go_back_to_be_proposed_one_at_a_time(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    bad_first: bool,
):
    bad = {
        "name": "write_research_plan",
        "args": {**PLAN, "note": "sources/a.md"},
        "id": "call-bad",
    }
    good = {"name": "write_research_plan", "args": PLAN, "id": "call-good"}
    together = AIMessage(
        content="", tool_calls=[bad, good] if bad_first else [good, bad]
    )
    model = ScriptedChatModel(replies=[together, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)

    refused = [m for m in model.requests[1] if isinstance(m, ToolMessage)]
    assert sorted(m.tool_call_id for m in refused) == ["call-bad", "call-good"]
    assert all(m.status == "error" and "once" in m.text for m in refused)
    assert [
        interrupt.value["args"]
        for interrupt in (await graph.aget_state(CONFIG)).interrupts
    ] == [PLAN]


async def test_research_whose_plans_keep_failing_fails_with_no_plan(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    bad = _call("write_research_plan", "call-bad", **{**PLAN, "note": "sources/a.md"})
    model = ScriptedChatModel(replies=[bad, bad, WRITE_PLAN])
    graph = _graph(sessions, run_id, tmp_path, model, Support(), refusals=1)

    with pytest.raises(PlansRefused):
        await _step(
            graph, {"messages": [HumanMessage(QUESTION)], "deep_research": True}
        )

    state = await graph.aget_state(CONFIG)
    assert len(model.requests) == 2
    assert state.interrupts == ()
    assert state.values.get("research_plan") is None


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
    left_out = {**PLAN, "note": "drafts/pods.md"}
    model = ScriptedChatModel(
        replies=[_call("write_research_plan", "call-left-out", **left_out), WRITE_PLAN]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    proposed = await _planned(graph)
    state, _ = await _step(
        graph,
        Command(
            resume={
                "type": "edit",
                "edited_action": {"name": "write_research_plan", "args": left_out},
            }
        ),
    )

    refusals = [
        m
        for m in model.requests[-1]
        if isinstance(m, ToolMessage) and m.name == "write_research_plan"
    ]
    assert len(refusals) == 2
    assert all(m.status == "error" for m in refusals)
    assert all("leaves drafts/pods.md out" in m.text for m in refusals)
    assert [event["note"] for event in proposed] == [PLAN["note"]]
    assert state.get("research_plan") is None


@pytest.mark.parametrize("note", [":(glob)k8s/pods.md", ":(top)drafts/pods.md"])
async def test_a_note_named_like_a_git_pathspec_is_checked_as_written(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path, note: str
):
    model = ScriptedChatModel(
        replies=[_call("write_research_plan", "call-plan", **{**PLAN, "note": note})]
    )
    ignored = _ignoring(tmp_path, "drafts/")
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    proposed = await _planned(graph)

    assert [event["note"] for event in proposed] == [note]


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
    elsewhere = {**PLAN, "note": "k8s/pods.md"}
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, _call("write_research_plan", "call-else", **elsewhere)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=ignored)

    proposed = await _planned(graph)

    refused = next(m for m in model.requests[1] if isinstance(m, ToolMessage))
    assert refused.status == "error"
    assert f"a {kind} stands at {blocker}" in refused.text
    assert [event["note"] for event in proposed] == ["k8s/pods.md"]


async def test_a_note_the_wiki_cant_check_goes_back_to_be_planned_again(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    async def failing(page: str) -> Unsaved | None:
        if page == "kubernetes/broken.md":
            raise WikiFailed("A git command on the wiki failed")
        return None

    broken = {**PLAN, "note": "kubernetes/broken.md"}
    model = ScriptedChatModel(
        replies=[_call("write_research_plan", "call-broken", **broken), WRITE_PLAN]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), unsaved=failing)

    proposed = await _planned(graph)

    refused = next(m for m in model.requests[1] if isinstance(m, ToolMessage))
    assert refused.status == "error"
    assert "couldn't check kubernetes/broken.md" in refused.text
    assert [event["note"] for event in proposed] == [PLAN["note"]]


async def test_a_discarded_plan_ends_the_research_with_nothing_researched(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[WRITE_PLAN, AIMessage(CONTAINERS)])
    support = Support()
    graph = _graph(sessions, run_id, tmp_path, model, support)

    await _planned(graph)
    state, progress = await _step(graph, Command(resume={"type": "reject"}))

    assert state["messages"][-1].text == discarded()
    assert len(model.requests) == 1
    assert state.get("research_plan") is None
    assert progress == []
    assert support.asked == []


async def test_a_round_that_leaves_sub_questions_unmarked_is_followed_by_the_next(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            AIMessage(CONTAINERS),
            MARK_SECOND,
            AIMessage(CONTAINERS),
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state, progress = await _step(graph, Command(resume={"type": "approve"}))

    told = model.requests[4][-1]
    assert isinstance(told, HumanMessage)
    assert told.text.startswith("Round 2 of 3.")
    assert "2. Who wrote the first pod?" in told.text
    assert "1. What does a pod run?" not in told.text
    assert state["research_round"] == 2
    assert [event["round"] for event in progress][-2:] == [2, 2]
    assert progress[-1]["steps"] == _steps("answered", "not_found")
    assert [round_["outcome"] for round_ in state["completion_gate"]] == ["unverified"]


async def test_the_gate_sends_back_a_report_that_leaves_a_sub_question_unmarked(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            AIMessage(CONTAINERS),
            MARK_SECOND,
            AIMessage(CONTAINERS),
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), rounds=1)

    await _planned(graph)
    state, _ = await _step(graph, Command(resume={"type": "approve"}))

    told = model.requests[4][-1]
    assert isinstance(told, HumanMessage)
    assert (
        "- Sub-question 2: Who wrote the first pod?\n  Sub-question 2 isn't marked "
        "answered or not_found with mark_sub_question" in told.text
    )
    assert "Sub-question 1" not in told.text
    assert "from the lines a researcher returned" in told.text
    assert "fetch_source" not in told.text
    assert [round_["outcome"] for round_ in state["completion_gate"]] == [
        "sent_back",
        "unverified",
    ]
    assert state["messages"][-1].text == NOT_FOUND + CONTAINERS


async def test_a_sub_question_marked_not_found_is_listed_without_a_repair(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, MARK_SECOND, AIMessage(CONTAINERS)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support())

    await _planned(graph)
    state, _ = await _step(graph, Command(resume={"type": "approve"}))

    assert len(model.requests) == 5
    gate = state["completion_gate"]
    assert [round_["outcome"] for round_ in gate] == ["unverified"]
    assert gate[-1]["claims"][-1] == {
        "claim": "Sub-question 2: Who wrote the first pod?",
        "failures": [
            {
                "check": "plan_answered",
                "reason": "Sub-question 2 is marked not_found",
            }
        ],
    }
    assert state["messages"][-1].text == NOT_FOUND + CONTAINERS


async def test_a_sub_question_still_uncovered_after_the_repairs_is_listed_unverified(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    wrong = _call(
        "mark_sub_question",
        "call-mark-1",
        number=1,
        status="answered",
        citation=f"[{PODS}:40]",
    )
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            wrong,
            AIMessage(CONTAINERS),
            AIMessage(CONTAINERS),
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, Support(), rounds=1)

    await _planned(graph)
    state, _ = await _step(graph, Command(resume={"type": "approve"}))

    gate = state["completion_gate"]
    assert [round_["outcome"] for round_ in gate] == ["sent_back", "unverified"]
    assert [
        (claim["claim"], [failure["check"] for failure in claim["failures"]])
        for claim in gate[-1]["claims"]
    ] == [
        (CONTAINERS, []),
        ("Sub-question 1: What does a pod run?", ["quote_exists"]),
        ("Sub-question 2: Who wrote the first pod?", ["plan_covered"]),
    ]
    assert state["messages"][-1].text == (
        "Couldn't verify: ` Sub-question 1: What does a pod run? `, "
        "` Sub-question 2: Who wrote the first pod? `\n\n"
        f"{CONTAINERS}"
    )
