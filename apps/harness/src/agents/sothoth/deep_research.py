from collections.abc import Awaitable, Callable, Mapping
from functools import cache
from pathlib import Path
from string import Template
from typing import Annotated, Any, Literal, NotRequired, TypedDict, override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain.tools import ToolRuntime
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    get_notification_metadata,
)
from langchain_core.tools import StructuredTool
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite
from pydantic import BaseModel, ConfigDict, Field

from src.agents.prompt import read_prompt
from src.core.config import DeepResearchSettings

DISCARDED = "The research plan was discarded, so no research was done."
"""The research agent's answer when the user discards its plan"""


class SubQuestionMark(TypedDict):
    status: Literal["answered", "not_found"]
    """Whether a source answers the sub-question"""

    citation: str | None
    """The citation of the lines that answer it, none when not found"""


class ResearchPlan(TypedDict):
    sub_questions: list[str]
    """What the research answers, in order, numbered from 1"""

    note: str
    """The wiki note the report updates or creates, as its path in the wiki"""


def _merged(
    marks: dict[str, SubQuestionMark] | None, update: dict[str, SubQuestionMark]
) -> dict[str, SubQuestionMark]:
    """marks with update's marks in place of theirs"""
    return {**(marks or {}), **update}


class DeepResearchState(AgentState):
    deep_research: NotRequired[bool]
    """Whether the user asked for deep research, which the agent must then plan"""

    research_plan: NotRequired[ResearchPlan | None]
    """The plan the user started, none before they do"""

    plan_marks: Annotated[NotRequired[dict[str, SubQuestionMark]], _merged]
    """Each marked sub-question's mark, by its number"""

    research_round: NotRequired[int]
    """The round the research is in, counted from 1 once the plan starts"""


class _PlanArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    sub_questions: list[str] = Field(min_length=1)
    """The sub-questions the user's question depends on, each one that sources can
    answer on its own"""

    note: str = Field(min_length=1)
    """The wiki note the report will update, or create when none fits, as its path in
    the wiki, such as subjects/history/first-program.md"""


class _MarkArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    number: int = Field(ge=1)
    """The sub-question's number in the plan, counted from 1"""

    status: Literal["answered", "not_found"]
    """answered when a source you read answers it, not_found when none does"""

    citation: str | None = None
    """For answered, the citation of the lines that answer it, such as
    [src_7f3a9c2e81b4:12]; none for not_found"""


@cache
def _deep_research_prompt() -> Template:
    """What the model is told when the user asked for deep research"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _round_prompt() -> Template:
    """What the model is told when it is sent into the next round"""
    return Template(read_prompt(Path(__file__).with_name("deep_research_round.md")))


def discarded(messages: list[AnyMessage]) -> bool:
    """Whether the user discarded the plan the last message proposed"""
    message = messages[-1]
    found = get_notification_metadata(message)
    return (
        isinstance(message, ToolMessage)
        and message.name == "write_research_plan"
        and found is not None
        and found["source"] == "hitl_interrupt_decision"
        and found.get("data", {}).get("decision") == "reject"
    )


def unmarked(plan: ResearchPlan, marks: Mapping[str, SubQuestionMark]) -> list[int]:
    """The numbers of the plan's sub-questions with no mark"""
    return [
        number
        for number in range(1, len(plan["sub_questions"]) + 1)
        if str(number) not in marks
    ]


async def _report_progress(
    plan: ResearchPlan, marks: Mapping[str, SubQuestionMark], round_: int, rounds: int
) -> None:
    """Sends the client the round, out of rounds, and each sub-question's mark, as
    the custom event deep_research_progress; round 0 is the plan waiting for the
    user"""
    await adispatch_custom_event(
        "deep_research_progress",
        {
            "round": round_,
            "maxRounds": rounds,
            "note": plan["note"],
            "steps": [
                {
                    "question": question,
                    "status": marks[str(number)]["status"]
                    if str(number) in marks
                    else "open",
                }
                for number, question in enumerate(plan["sub_questions"], 1)
            ],
        },
    )


class DeepResearchMiddleware(AgentMiddleware[DeepResearchState]):
    state_schema = DeepResearchState

    def __init__(self, settings: DeepResearchSettings) -> None:
        """Makes deep research plan first, research in rounds and mark each
        sub-question, reporting its progress to the client"""
        super().__init__()
        self._settings = settings
        """How many rounds the research takes at most"""

        self.tools = [
            StructuredTool.from_function(
                coroutine=self._write_plan,
                name="write_research_plan",
                description="Proposes the research plan, which the user starts, "
                "edits or discards before you research",
                infer_schema=False,
                args_schema=_PlanArgs,
            ),
            StructuredTool.from_function(
                coroutine=self._mark,
                name="mark_sub_question",
                description="Marks one sub-question of the plan answered, with the "
                "citation of the lines that answer it, or not_found",
                infer_schema=False,
                args_schema=_MarkArgs,
            ),
        ]

    async def _write_plan(
        self, sub_questions: list[str], note: str, runtime: ToolRuntime
    ) -> Command:
        """write_research_plan, which runs once the user starts the plan"""
        return Command(
            update={
                "research_plan": ResearchPlan(sub_questions=sub_questions, note=note),
                "plan_marks": Overwrite({}),
                "research_round": 1,
                "messages": [
                    ToolMessage(
                        "The user started the plan. Round 1 of "
                        f"{self._settings.max_rounds} begins.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
            }
        )

    async def _mark(
        self,
        number: int,
        status: Literal["answered", "not_found"],
        runtime: ToolRuntime,
        citation: str | None = None,
    ) -> str | Command:
        """mark_sub_question"""
        plan: ResearchPlan = runtime.state["research_plan"]
        if number > len(plan["sub_questions"]):
            return f"The plan has {len(plan['sub_questions'])} sub-questions."
        if (status == "answered") != (citation is not None):
            return "Give a citation for answered, and none for not_found."
        return Command(
            update={
                "plan_marks": {
                    str(number): SubQuestionMark(status=status, citation=citation)
                },
                "messages": [
                    ToolMessage(
                        f"Marked sub-question {number} {status}.",
                        tool_call_id=runtime.tool_call_id,
                    )
                ],
            }
        )

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """In deep research, adds its prompt and offers only write_research_plan until
        the plan starts, then mark_sub_question as well; offers neither otherwise"""
        write_plan, mark = self.tools
        tools = [tool for tool in request.tools if tool not in self.tools]
        if not request.state.get("deep_research"):
            return await handler(request.override(tools=tools))
        prompt = _deep_research_prompt().substitute(
            max_rounds=self._settings.max_rounds
        )
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{prompt}"},
                    ]
                ),
                tools=[write_plan]
                if request.state.get("research_plan") is None
                else [*tools, mark],
            )
        )

    @override
    async def abefore_agent(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no plan"""
        return {"research_plan": None, "plan_marks": Overwrite({}), "research_round": 0}

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends the research call when the user discarded the plan, and reports the
        progress of a started one"""
        if discarded(state["messages"]):
            return {"messages": [AIMessage(DISCARDED)], "jump_to": "end"}
        plan = state.get("research_plan")
        if state.get("deep_research") and plan is not None:
            await _report_progress(
                plan,
                state.get("plan_marks", {}),
                state["research_round"],
                self._settings.max_rounds,
            )
        return None

    @override
    async def aafter_model(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Reports a proposed plan as round 0 while it waits for the user"""
        message = state["messages"][-1]
        proposed = next(
            (
                call["args"]
                for call in getattr(message, "tool_calls", [])
                if call["name"] == "write_research_plan"
            ),
            None,
        )
        if state.get("research_plan") is None and proposed is not None:
            await _report_progress(
                ResearchPlan(
                    sub_questions=list(proposed.get("sub_questions", [])),
                    note=str(proposed.get("note", "")),
                ),
                {},
                0,
                self._settings.max_rounds,
            )
        return None

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Sends deep research back to plan when it ended with none, or into the next
        round while sub-questions are unmarked and rounds are left"""
        if not state.get("deep_research") or discarded(state["messages"][:-1]):
            return None
        plan = state.get("research_plan")
        if plan is None:
            return {
                "messages": [
                    HumanMessage("Call write_research_plan before you research.")
                ],
                "jump_to": "model",
            }
        open_numbers = unmarked(plan, state.get("plan_marks", {}))
        next_round = state["research_round"] + 1
        if not open_numbers or next_round > self._settings.max_rounds:
            return None
        return {
            "research_round": next_round,
            "messages": [
                HumanMessage(
                    _round_prompt().substitute(
                        round=next_round,
                        max_rounds=self._settings.max_rounds,
                        unmarked="\n".join(
                            f"{number}. {plan['sub_questions'][number - 1]}"
                            for number in open_numbers
                        ),
                    )
                )
            ],
            "jump_to": "model",
        }
