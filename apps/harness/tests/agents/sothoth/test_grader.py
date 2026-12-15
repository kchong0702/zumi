from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents import build_agent, load_agents
from src.agents.sothoth.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.deep_research import DeepResearchMiddleware
from src.agents.sothoth.grader import GraderMiddleware
from src.agents.sothoth.sources_middleware import (
    SourcesMiddleware,
    UncitedReadsMiddleware,
)
from src.agents.sothoth.tools import fetch_source_tool
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    get_settings,
)
from tests.agents.sothoth.test_completion_gate import (
    CONTAINERS,
    FETCH_PODS,
    PODS,
    Crossref,
    Support,
)
from tests.agents.sothoth.test_deep_research import (
    CONFIG,
    MARK_FIRST,
    MARK_SECOND,
    NOT_FOUND,
    QUESTION,
    WRITE_PLAN,
    _kept,
)
from tests.agents.sothoth.test_sources import _reader
from tests.conftest import DATABASE_URL, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

REPAIRED = f"{CONTAINERS} No source I read says who wrote the first pod."
GAP = "Sub-question 2 isn't named as one the report couldn't answer."
NAMES_UNANSWERED = "The report names each sub-question it couldn't answer"


def _grade(result: str, gap: str | None = None) -> AIMessage:
    """A grader's reply: result, with one criterion that fails with gap or passes"""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "GraderResponse",
                "args": {
                    "result": result,
                    "explanation": "One item is missing." if gap else "All hold.",
                    "criteria": [
                        {"name": NAMES_UNANSWERED, "passed": False, "gap": gap}
                        if gap
                        else {"name": NAMES_UNANSWERED, "passed": True}
                    ],
                },
                "id": "grade",
            }
        ],
    )


def _graph(
    engine: AsyncEngine,
    run_id: str,
    wiki: Path,
    model: ScriptedChatModel,
    grader: Callable[[], BaseChatModel],
    max_grades: int = 3,
) -> CompiledStateGraph:
    settings = get_settings()
    reader = _reader(engine, run_id, wiki)
    return build_agent(
        load_agents(settings.agents)["sothoth"],
        model=model,
        recursion_limit=settings.recursion_limit,
        tools=[fetch_source_tool(reader, 2000)],
        middleware=[
            UncitedReadsMiddleware(reader),
            HumanInTheLoopMiddleware(
                {
                    "write_research_plan": {
                        "allowed_decisions": ["approve", "edit", "reject"]
                    }
                },
                interrupt_mode="per_call",
            ),
            SourcesMiddleware(reader),
            GraderMiddleware(reader, grader, "deep-research-grader", max_grades),
            CompletionGateMiddleware(
                reader, Support(), Crossref(), CompletionGateSettings(), None
            ),
            DeepResearchMiddleware(DeepResearchSettings(max_rounds=1), _kept),
        ],
        wiki=wiki,
        checkpointer=InMemorySaver(),
    )


async def _researched(graph: CompiledStateGraph) -> dict[str, Any]:
    """Asks QUESTION in deep research and starts the plan, returning the state once
    the research ends"""
    await graph.ainvoke(
        {"messages": [HumanMessage(QUESTION)], "deep_research": True}, CONFIG
    )
    await graph.ainvoke(Command(resume={"type": "approve"}), CONFIG)
    return (await graph.aget_state(CONFIG)).values


def _payload(grader: ScriptedChatModel, call: int) -> str:
    """What the grader was given to grade on its call'th call"""
    return grader.requests[call][-1].text


async def test_a_deep_report_missing_a_rubric_item_is_sent_back_and_repaired(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            MARK_SECOND,
            AIMessage(CONTAINERS),
            AIMessage(REPAIRED),
        ]
    )
    grader = ScriptedChatModel(
        replies=[_grade("needs_revision", GAP), _grade("satisfied")]
    )

    state = await _researched(_graph(engine, run_id, tmp_path, model, lambda: grader))

    told = model.requests[5][-1]
    assert isinstance(told, HumanMessage)
    assert f"<gap untrusted>\n{NAMES_UNANSWERED}: {GAP}\n</gap>" in told.text
    assert "end with your whole report again" in told.text
    assert state["messages"][-1].text == NOT_FOUND + REPAIRED
    assert [round_["outcome"] for round_ in state["completion_gate"]] == [
        "unverified",
        "unverified",
    ]
    assert state["_rubric_status"] == "satisfied"
    assert [grade["result"] for grade in state["_rubric_evaluations"]] == [
        "needs_revision",
        "satisfied",
    ]
    assert "2. Who wrote the first pod?" in state["rubric"]
    first, second = _payload(grader, 0), _payload(grader, 1)
    assert state["rubric"].strip() in first
    assert f"[user] {QUESTION}" in first
    assert "2. Who wrote the first pod?: not_found" in first
    assert f"{PODS}: Pods, https://example.org/pods" in first
    assert f"[assistant] {NOT_FOUND}{CONTAINERS}" in first
    assert f"[assistant] {NOT_FOUND}{REPAIRED}" in second
    assert "fetch_source" not in first
    assert "mark_sub_question" not in first


async def test_the_completion_gate_checks_a_report_before_the_grader_grades_it(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            MARK_SECOND,
            AIMessage(f"A pod runs one or more containers [{PODS}:40]."),
            AIMessage(CONTAINERS),
        ]
    )
    grader = ScriptedChatModel(replies=[_grade("satisfied")])

    state = await _researched(_graph(engine, run_id, tmp_path, model, lambda: grader))

    assert [round_["outcome"] for round_ in state["completion_gate"]] == [
        "sent_back",
        "unverified",
    ]
    assert len(grader.requests) == 1
    assert f"[assistant] {NOT_FOUND}{CONTAINERS}" in _payload(grader, 0)
    assert ":40]" not in _payload(grader, 0)


async def test_a_report_still_missing_an_item_after_max_grades_is_shown_as_it_is(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            MARK_SECOND,
            AIMessage(CONTAINERS),
            AIMessage(REPAIRED),
        ]
    )
    grader = ScriptedChatModel(replies=[_grade("needs_revision", GAP)])

    state = await _researched(
        _graph(engine, run_id, tmp_path, model, lambda: grader, max_grades=2)
    )

    assert len(grader.requests) == 2
    assert len(model.requests) == 6
    assert state["messages"][-1].text == NOT_FOUND + REPAIRED
    assert state["_rubric_status"] == "max_iterations_reached"


async def test_a_grader_that_cannot_run_leaves_the_report_as_it_is(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    def no_gateway() -> BaseChatModel:
        raise ValueError("glm models need the gateway")

    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, MARK_SECOND, AIMessage(CONTAINERS)]
    )

    state = await _researched(_graph(engine, run_id, tmp_path, model, no_gateway))

    assert state["messages"][-1].text == NOT_FOUND + CONTAINERS
    assert state["_rubric_status"] == "grader_error"


async def test_an_answer_that_is_not_deep_research_is_not_graded(
    engine: AsyncEngine, run_id: str, tmp_path: Path
):
    model = ScriptedChatModel(replies=[FETCH_PODS, AIMessage(CONTAINERS)])
    grader = ScriptedChatModel(replies=[_grade("needs_revision", GAP)])

    state = await _graph(engine, run_id, tmp_path, model, lambda: grader).ainvoke(
        {"messages": [HumanMessage(QUESTION)]}, CONFIG
    )

    assert state["messages"][-1].text == CONTAINERS
    assert grader.requests == []
