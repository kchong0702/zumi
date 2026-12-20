from collections.abc import Callable
from pathlib import Path
from typing import Any, override
from uuid import UUID, uuid4

import pytest
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    HumanInTheLoopMiddleware,
    hook_config,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth.checks.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.checks.grader import GraderMiddleware
from src.agents.sothoth.middlewares.deep_research import DeepResearchMiddleware
from src.agents.sothoth.middlewares.sources_middleware import (
    CitedReadsMiddleware,
    SourcesMiddleware,
)
from src.agents.sothoth.tools import fetch_source_tool
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    get_settings,
)
from src.core.wiki import WIKI_PERMISSIONS
from src.infrastructure import configure_run_traces, shutdown_run_traces, traced_run
from tests.agents.sothoth.test_completion_gate import (
    CONTAINERS,
    FETCH_PODS,
    PODS,
    Crossref,
    Support,
    _checks,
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
from tests.agents.sothoth.test_unverified_notice import _no_results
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
LISTED = (
    "Couldn't verify: ` Sub-question 2: Who wrote the first pod? `, "
    f"` {NAMES_UNANSWERED} `\n\n"
)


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


class _GradesOnce(ScriptedChatModel):
    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Its one reply on the first call, then fails as a gateway that went down"""
        if self.requests:
            raise ValueError("The gateway is down")
        return super()._generate(messages, stop, run_manager, **kwargs)


class _SendsBackOnce(AgentMiddleware):
    def __init__(self) -> None:
        """Sends the model back once when the agent ends, as a wiki page check does"""
        super().__init__()
        self.sent = False

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        if self.sent:
            return None
        self.sent = True
        return {"messages": [HumanMessage("Fix the page.")], "jump_to": "model"}


def _graph(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    model: ScriptedChatModel,
    grader: Callable[[], BaseChatModel],
    max_grades: int = 3,
    page_check: AgentMiddleware | None = None,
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
            *([] if page_check is None else [page_check]),
            SourcesMiddleware(reader),
            GraderMiddleware(
                reader,
                grader,
                "deep_research_grader",
                max_grades,
                CompletionGateSettings().max_answer_chars,
            ),
            CompletionGateMiddleware(
                reader,
                Support(),
                Crossref(),
                _no_results,
                CompletionGateSettings(),
                None,
            ),
            DeepResearchMiddleware(DeepResearchSettings(max_rounds=1), _kept),
        ],
        routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    ).copy(update={"checkpointer": InMemorySaver()})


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
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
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

    state = await _researched(_graph(sessions, run_id, tmp_path, model, lambda: grader))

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
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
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

    state = await _researched(_graph(sessions, run_id, tmp_path, model, lambda: grader))

    assert [round_["outcome"] for round_ in state["completion_gate"]] == [
        "sent_back",
        "unverified",
    ]
    assert len(grader.requests) == 1
    assert f"[assistant] {NOT_FOUND}{CONTAINERS}" in _payload(grader, 0)
    assert ":40]" not in _payload(grader, 0)


async def test_a_report_still_missing_an_item_after_max_grades_lists_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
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
        _graph(sessions, run_id, tmp_path, model, lambda: grader, max_grades=2)
    )

    assert len(grader.requests) == 2
    assert len(model.requests) == 6
    assert state["messages"][-1].text == LISTED + REPAIRED
    assert state["_rubric_status"] == "max_iterations_reached"


async def test_the_grade_that_ends_grading_is_the_rubric_check_feedback_on_the_trace(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    mlflow_experiment: str,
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
    connecting = configure_run_traces(get_settings())
    assert connecting is not None
    connecting.join()

    with traced_run(
        "sothoth", "user", "t", uuid4(), "research", "real", QUESTION
    ) as span:
        await _researched(
            _graph(sessions, run_id, tmp_path, model, lambda: grader, max_grades=2)
        )
    shutdown_run_traces(get_settings().evals.shutdown_grace_s)

    assert _checks(span.trace_id)["rubric_check"] == (
        False,
        f"- {NAMES_UNANSWERED}: {GAP}",
        "deep_research_grader",
    )


@pytest.mark.parametrize("copied", [True, False])
async def test_a_report_written_again_after_grading_stopped_still_lists_once(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    tmp_path: Path,
    copied: bool,
):
    model = ScriptedChatModel(
        replies=[
            WRITE_PLAN,
            FETCH_PODS,
            MARK_FIRST,
            MARK_SECOND,
            AIMessage(CONTAINERS),
            AIMessage(LISTED + CONTAINERS if copied else CONTAINERS),
        ]
    )
    grader = ScriptedChatModel(replies=[_grade("needs_revision", GAP)])

    state = await _researched(
        _graph(
            sessions,
            run_id,
            tmp_path,
            model,
            lambda: grader,
            max_grades=1,
            page_check=_SendsBackOnce(),
        )
    )

    assert len(grader.requests) == 1
    assert len(model.requests) == 6
    assert state["messages"][-1].text == LISTED + CONTAINERS
    assert [
        [claim["claim"] for claim in round_["claims"] if claim["failures"]]
        for round_ in state["completion_gate"]
    ] == [["Sub-question 2: Who wrote the first pod?", NAMES_UNANSWERED]] * 2


async def test_a_grader_that_fails_after_a_revision_lists_the_items_it_found_missing(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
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
    grader = _GradesOnce(replies=[_grade("needs_revision", GAP)])

    state = await _researched(_graph(sessions, run_id, tmp_path, model, lambda: grader))

    assert len(grader.requests) == 1
    assert state["messages"][-1].text == LISTED + REPAIRED
    assert state["_rubric_status"] == "grader_error"


async def test_a_report_the_grader_fails_lists_the_items_it_found_missing(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, MARK_SECOND, AIMessage(CONTAINERS)]
    )
    grader = ScriptedChatModel(replies=[_grade("failed", GAP)])

    state = await _researched(_graph(sessions, run_id, tmp_path, model, lambda: grader))

    assert state["messages"][-1].text == LISTED + CONTAINERS
    assert state["_rubric_status"] == "failed"


async def test_a_grader_that_cannot_run_lists_only_what_the_gate_listed(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    def no_gateway() -> BaseChatModel:
        raise ValueError("glm models need the gateway")

    model = ScriptedChatModel(
        replies=[WRITE_PLAN, FETCH_PODS, MARK_FIRST, MARK_SECOND, AIMessage(CONTAINERS)]
    )

    state = await _researched(_graph(sessions, run_id, tmp_path, model, no_gateway))

    assert state["messages"][-1].text == NOT_FOUND + CONTAINERS
    assert state["_rubric_status"] == "grader_error"


async def test_an_answer_that_is_not_deep_research_is_not_graded(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(replies=[FETCH_PODS, AIMessage(CONTAINERS)])
    grader = ScriptedChatModel(replies=[_grade("needs_revision", GAP)])

    state = await _graph(sessions, run_id, tmp_path, model, lambda: grader).ainvoke(
        {"messages": [HumanMessage(QUESTION)]}, CONFIG
    )

    assert state["messages"][-1].text == CONTAINERS
    assert grader.requests == []
