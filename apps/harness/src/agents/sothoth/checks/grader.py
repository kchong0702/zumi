from collections.abc import Callable
from functools import cache, partial
from pathlib import Path
from string import Template
from typing import Any, override
from uuid import uuid4

from deepagents.middleware.rubric import (
    _MAX_TRANSCRIPT_CHARS_PER_MESSAGE,
    RubricEvaluation,
    RubricMiddleware,
    RubricState,
)
from langchain.agents.middleware import hook_config
from langchain.agents.middleware.internal_call_transformer import (
    internal_call_metadata,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime
from z0_guardrail import untrusted

from src.agents.prompt import read_prompt
from src.agents.sothoth.checks.completion_gate import GateState, relisted
from src.agents.sothoth.middlewares.deep_research import ResearchPlan
from src.infrastructure import log_check
from src.infrastructure.sources import SourceReader
from src.shared.author.enums import Author


class GraderState(RubricState, GateState):
    pass


@cache
def _grader_prompt() -> str:
    """The grader's system prompt"""
    return read_prompt(Path(__file__).parents[1] / "prompts/checks/grader.md")


@cache
def _rubric_prompt() -> Template:
    """The rubric a deep research report is graded against"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/checks/grader_rubric.md")
    )


@cache
def _revision_prompt() -> Template:
    """What the model is told when the grader finds rubric items missing"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/checks/grader_revision.md")
    )


def _parts(text: str) -> list[str]:
    """text in consecutive parts short enough that the grader sees each whole"""
    size = _MAX_TRANSCRIPT_CHARS_PER_MESSAGE
    return [text[start : start + size] for start in range(0, len(text), size)]


def _log_grade(name: str, evaluation: RubricEvaluation) -> None:
    """Logs a grade that ended its grading, by the judge named name, as the rubric
    check's feedback on the run's trace, with each rubric item it found missing"""
    if evaluation["result"] == "needs_revision":
        return
    log_check(
        "rubric_check",
        evaluation["result"] == "satisfied",
        "\n".join(
            f"- {criterion['name']}: {criterion.get('gap', '')}"
            for criterion in evaluation["criteria"]
            if not criterion["passed"]
        )
        or f"{evaluation['result']}: {evaluation['explanation']}",
        name,
    )


class GraderMiddleware(RubricMiddleware):
    state_schema = GraderState

    def __init__(
        self,
        reader: SourceReader,
        model: Callable[[], BaseChatModel],
        name: str,
        max_grades: int,
        max_answer_chars: int,
    ) -> None:
        """Grades a deep research report, once the completion gate let it through,
        against a rubric fixed when its plan started, with a new chat model from model
        on the question, the plan's marks, the ledger and the report, sending the
        model back with what it misses at most max_grades - 1 times, and lists in the
        gate's first paragraph each item still missing when grading stops, logging
        the grade that ends it on the run's trace"""
        super().__init__(
            model=name,
            system_prompt=_grader_prompt(),
            max_iterations=max_grades,
            on_evaluation=partial(_log_grade, name),
        )
        self._reader = reader
        """Reads the run's ledger"""

        self._new_model = model
        """Makes the grader's chat model when it first grades, so one that can't be
        made fails the grade rather than the run"""

        self._max_answer_chars = max_answer_chars
        """The gate's max_answer_chars, which its first paragraph was built with"""

    @override
    def _ensure_grader(self) -> Any:
        """The grader agent, on a chat model made now when there is none yet"""
        if self._grader is None:
            self._model = self._new_model()
        return super()._ensure_grader()

    @staticmethod
    @override
    def _grader_invocation_config(metadata: dict[str, str]) -> RunnableConfig:
        """The grader's config, marked internal so its calls never reach the client"""
        config = RubricMiddleware._grader_invocation_config(metadata)
        return {
            "metadata": {
                **config.get("metadata", {}),
                "lc_source": "grader",
                **internal_call_metadata(),
            }
        }

    @staticmethod
    @override
    def _revision_prompt(evaluation: RubricEvaluation) -> str:
        """What the model is told of each rubric item the grade found missing, or of
        the grade when it names none"""
        missing = [
            f"{criterion['name']}: {criterion.get('gap', '')}"
            for criterion in evaluation["criteria"]
            if not criterion["passed"]
        ] or [evaluation["explanation"]]
        return _revision_prompt().substitute(
            gaps="\n".join(f"- {untrusted('gap', gap)}" for gap in missing)
        )

    async def _materials(
        self, state: GraderState, plan: ResearchPlan
    ) -> list[AnyMessage]:
        """What the grader reads in place of the agent's transcript: the question, the
        plan's marks, the ledger and the report"""
        marks = state.get("plan_marks", {})
        question = next(
            (
                message
                for message in state["messages"]
                if message.id == state.get("turn_message_id")
            ),
            None,
        )
        reads = await self._reader.reads()
        steps = "\n".join(
            f"{number}. {sub_question}: "
            + (
                "unmarked"
                if (mark := marks.get(str(number))) is None
                else mark["status"]
                + ("" if mark["citation"] is None else f", citing {mark['citation']}")
            )
            for number, sub_question in enumerate(plan["sub_questions"], 1)
        )
        ledger = "\n".join(
            f"{read.snapshot_id}: {read.title or 'untitled'}, "
            f"{read.address}"
            + ("" if read.doi is None else f", DOI {read.doi}")
            + (", given by the user" if read.found_by == Author.user else "")
            for read in reads
        )
        return [
            *([] if question is None else [HumanMessage(question.text)]),
            *(
                ToolMessage(part, name="plan", tool_call_id="plan")
                for part in _parts(steps)
            ),
            *(
                ToolMessage(part, name="ledger", tool_call_id="ledger")
                for part in _parts(ledger or "No source was read.")
            ),
            *(AIMessage(part) for part in _parts(state["messages"][-1].text)),
        ]

    def _missing_listed(self, state: GraderState) -> dict[str, Any] | None:
        """The report and the gate's last round listing each rubric item that the
        research call's latest grade naming items found missing, once grading stopped
        other than satisfied"""
        if state.get("_rubric_status") in (None, "satisfied", "needs_revision"):
            return None
        missing = next(
            (
                [
                    criterion["name"]
                    for criterion in evaluation["criteria"]
                    if not criterion["passed"]
                ]
                for evaluation in reversed(state.get("_rubric_evaluations", []))
                if evaluation["grading_run_id"] == state.get("_current_grading_run_id")
                and evaluation["criteria"]
            ),
            [],
        )
        if not missing:
            return None
        answer = state["messages"][-1]
        rounds = state["completion_gate"]
        text, last = relisted(answer.text, rounds[-1], missing, self._max_answer_chars)
        return {
            "messages": [answer.model_copy(update={"content": text})],
            "completion_gate": [*rounds[:-1], last],
        }

    @override
    async def abefore_agent(
        self, state: GraderState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts each research call with no rubric, so only a started plan is
        graded"""
        return {"rubric": "", "_active_rubric": ""}

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: GraderState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Grades a started deep research report against its plan's rubric, sending the
        model back with what it misses while grades are left, and grades a research
        call's report no more once a grade ended its grading, but lists each item the
        last grade found missing on each end after grading stopped unsatisfied"""
        plan = state.get("research_plan")
        if not state.get("deep_research") or plan is None:
            return None
        rubric = _rubric_prompt().substitute(
            sub_questions="\n   ".join(
                f"{number}. {sub_question}"
                for number, sub_question in enumerate(plan["sub_questions"], 1)
            )
        )
        started: dict[str, Any] = {}
        if state.get("_active_rubric") != rubric:
            started = {
                "rubric": rubric,
                "_active_rubric": rubric,
                "_rubric_iterations": 0,
                "_rubric_status": None,
                "_current_grading_run_id": str(uuid4()),
                "_rubric_criteria": [],
            }
        elif state.get("_rubric_status") not in (None, "needs_revision"):
            return self._missing_listed(state)
        graded = await super().aafter_agent(
            {**state, **started, "messages": await self._materials(state, plan)},
            runtime,
        )
        update = {**started, **(graded or {})}
        return {**update, **(self._missing_listed({**state, **update}) or {})}
