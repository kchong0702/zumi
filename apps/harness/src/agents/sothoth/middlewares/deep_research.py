import re
import time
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
    HumanMessage,
    SystemMessage,
    ToolCall,
    ToolMessage,
    get_notification_metadata,
)
from langchain_core.tools import StructuredTool
from langgraph.runtime import Runtime
from langgraph.types import Command, Overwrite
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from src.agents.prompt import read_prompt
from src.agents.sothoth.errors import PlansRefused
from src.core.config import DeepResearchSettings
from src.core.wiki import wiki_writable
from src.infrastructure.wiki import Unsaved, WikiFailed

UnsavedPage = Callable[[str], Awaitable[Unsaved | None]]
"""What keeps the run from saving a page, by its path from the wiki's root, none when
nothing does; raises WikiFailed when it can't tell"""


class SubQuestionMark(TypedDict):
    status: Literal["answered", "not_found"]
    """Whether a source answers the sub-question"""

    citation: str | None
    """The citation of the lines that answer it, none when not found"""


class ResearchPlan(TypedDict):
    sub_questions: list[str]
    """What the research answers, in order, numbered from 1"""

    note: str
    """The page of the user's wiki the report updates or creates, as its path from
    the wiki's root"""


ResearchLimit = Literal["time", "spend", "searches", "page_reads"]
"""A limit a research call stopped at"""

RESEARCHER = "researcher"
"""The subagent deep research gives each sub-question of its plan to"""

PLAN_DISCARDED = "deep_research_discarded"
"""The custom event that says the user discarded the plan, and the key that marks the
message after it"""


def _merged(
    marks: dict[str, SubQuestionMark], update: dict[str, SubQuestionMark]
) -> dict[str, SubQuestionMark]:
    """marks with update's marks in place of theirs"""
    return {**marks, **update}


class DeepResearchState(AgentState):
    deep_research: NotRequired[bool]
    """Whether the user asked for deep research, which the agent must then plan"""

    research_plan: NotRequired[ResearchPlan | None]
    """The plan the user started, none before they do"""

    plan_marks: Annotated[NotRequired[dict[str, SubQuestionMark]], _merged]
    """Each marked sub-question's mark, by its number"""

    research_round: NotRequired[int]
    """The round the research is in, counted from 1 once the plan starts"""

    plan_refusals: NotRequired[int]
    """How many proposed plans the research call sent back to the model"""

    research_limit: NotRequired[ResearchLimit | None]
    """The first limit the research call stopped at, none while it reaches none"""

    research_started_at: NotRequired[float | None]
    """When the research call started researching, in seconds since the epoch; for
    deep research, when the user started its plan"""


class _PlanArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    sub_questions: list[str] = Field(min_length=1)
    """The sub-questions the user's question depends on, each one that sources can
    answer on its own"""

    note: str
    """The page of the user's wiki the report will update, or create when there is
    none, as its path from the wiki's root, such as history/first-program.md"""

    @field_validator("note")
    @classmethod
    def _a_page_path(cls, note: str) -> str:
        """Refuses a note that isn't the path from the wiki's root of a markdown page
        the research agent may write, or that holds a control character"""
        if (
            not note.endswith(".md")
            or re.search(r"[\x00-\x1f\x7f-\x9f]", note)
            or not wiki_writable(note)
        ):
            raise ValueError(
                "The note must be a markdown page's path from the wiki's root that you "
                "may write, in a subject folder, outside sources/ and dot folders, with "
                "no control characters, such as history/first-program.md"
            )
        return note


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
def discarded() -> str:
    """The research agent's answer when the user discards its plan"""
    return read_prompt(
        Path(__file__).parents[1] / "prompts/middlewares/deep_research_discarded.md"
    )


@cache
def _deep_research_prompt() -> Template:
    """What the model is told when the user asked for deep research"""
    return Template(
        read_prompt(Path(__file__).parents[1] / "prompts/middlewares/deep_research.md")
    )


@cache
def _note_prompt() -> Template:
    """What the model is told about the plan's note once the plan starts in a run with
    the wiki"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/middlewares/deep_research_note.md"
        )
    )


@cache
def _round_prompt() -> Template:
    """What the model is told when it is sent into the next round"""
    return Template(
        read_prompt(
            Path(__file__).parents[1] / "prompts/middlewares/deep_research_round.md"
        )
    )


async def _report_progress(
    plan: ResearchPlan,
    note: str | None,
    marks: Mapping[str, SubQuestionMark],
    round_: int,
    rounds: int,
) -> None:
    """Sends the client deep_research_progress: the round, 0 while the plan waits,
    the note the report goes in, none without the wiki, and each sub-question's mark"""
    await adispatch_custom_event(
        "deep_research_progress",
        {
            "round": round_,
            "maxRounds": rounds,
            "note": note,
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

    def __init__(
        self, settings: DeepResearchSettings, unsaved: UnsavedPage | None
    ) -> None:
        """Makes deep research plan first, research in rounds, mark each sub-question
        and, in a run with the wiki, write the report into the plan's note, which
        nothing told by unsaved may keep from being saved, reporting its progress to
        the client"""
        super().__init__()
        self._settings = settings
        """How many rounds the research takes at most"""

        self._unsaved = unsaved
        """What keeps the run from saving a page, none in a run without the wiki,
        whose report goes into no note"""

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

    def _too_many(self, sub_questions: list[str]) -> str | None:
        """Why a plan of sub_questions gives more sub-questions than researchers, none
        when it doesn't"""
        if len(sub_questions) <= self._settings.max_subagents:
            return None
        return (
            f"Plan at most {self._settings.max_subagents} sub-questions: each goes to "
            "its own researcher."
        )

    async def _left_out(self, note: str) -> str | None:
        """Why the run can't save a report written into note, none when it can"""
        if self._unsaved is None:
            return None
        try:
            unsaved = await self._unsaved(note)
        except WikiFailed:
            return f"The wiki couldn't check {note}. Choose another note."
        if unsaved is None:
            return None
        if unsaved.reason == "ignored":
            return (
                f"The wiki's .gitignore leaves {note} out, so a report written there "
                "is never saved. Choose another note."
            )
        return (
            f"In the wiki a {unsaved.reason} stands at {unsaved.path}, so a report "
            f"can't be written at {note}. Choose another note."
        )

    async def _write_plan(
        self, sub_questions: list[str], note: str, runtime: ToolRuntime
    ) -> ToolMessage | Command:
        """write_research_plan, which runs once the user starts the plan, starting
        the research's clock, and fails when it has more sub-questions than researchers
        or the run can't save a report written into its note"""
        if refused := self._too_many(sub_questions) or await self._left_out(note):
            return ToolMessage(
                refused,
                tool_call_id=runtime.tool_call_id,
                name="write_research_plan",
                status="error",
            )
        return Command(
            update={
                "research_plan": ResearchPlan(sub_questions=sub_questions, note=note),
                "plan_marks": Overwrite({}),
                "research_round": 1,
                "research_started_at": time.time(),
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
        plan: ResearchPlan | None = runtime.state.get("research_plan")
        if plan is None:
            return "No plan has started, so there is nothing to mark."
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
        """In deep research, adds its prompt and forces write_research_plan until the
        plan starts, then offers mark_sub_question; offers neither otherwise"""
        write_plan, mark = self.tools
        tools = [tool for tool in request.tools if tool not in self.tools]
        if not request.state.get("deep_research"):
            return await handler(request.override(tools=tools))
        prompt = _deep_research_prompt().substitute(
            max_rounds=self._settings.max_rounds,
            max_subagents=self._settings.max_subagents,
        )
        system_message = SystemMessage(
            content_blocks=[
                *request.system_message.content_blocks,
                {"type": "text", "text": f"\n\n{prompt}"},
            ]
        )
        plan: ResearchPlan | None = request.state.get("research_plan")
        if plan is None:
            return await handler(
                request.override(
                    system_message=system_message,
                    tools=[write_plan],
                    tool_choice="write_research_plan",
                )
            )
        if self._unsaved is not None:
            system_message = SystemMessage(
                content_blocks=[
                    *system_message.content_blocks,
                    {
                        "type": "text",
                        "text": f"\n\n{_note_prompt().substitute(note=plan['note'])}",
                    },
                ]
            )
        return await handler(
            request.override(system_message=system_message, tools=[*tools, mark])
        )

    @override
    async def abefore_agent(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no plan"""
        return {
            "research_plan": None,
            "plan_marks": Overwrite({}),
            "research_round": 0,
            "plan_refusals": 0,
        }

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends the research call when the user discarded the plan, telling the client
        deep_research_discarded, and reports the progress of a started one"""
        last = state["messages"][-1]
        decided = get_notification_metadata(last)
        if (
            isinstance(last, ToolMessage)
            and last.name == "write_research_plan"
            and decided is not None
            and decided["source"] == "hitl_interrupt_decision"
            and decided["data"]["decision"] == "reject"
        ):
            await adispatch_custom_event(PLAN_DISCARDED, {})
            return {
                "messages": [
                    AIMessage(discarded(), additional_kwargs={PLAN_DISCARDED: True})
                ],
                "jump_to": "end",
            }
        plan = state.get("research_plan")
        if state.get("deep_research") and plan is not None:
            await _report_progress(
                plan,
                plan["note"] if self._unsaved is not None else None,
                state.get("plan_marks", {}),
                state["research_round"],
                self._settings.max_rounds,
            )
        return None

    def _sent_back(
        self, state: DeepResearchState, calls: list[ToolCall], reason: str
    ) -> dict[str, Any]:
        """Answers each of a proposal's calls with reason as a failed call and sends the
        model back; raises PlansRefused once max_plan_refusals plans were sent back"""
        refusals = state.get("plan_refusals", 0)
        if refusals >= self._settings.max_plan_refusals:
            raise PlansRefused(refusals)
        return {
            "messages": [
                ToolMessage(
                    reason, tool_call_id=call["id"], name=call["name"], status="error"
                )
                for call in calls
            ],
            "plan_refusals": refusals + 1,
            "jump_to": "model",
        }

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Sends a proposed plan that write_research_plan would refuse, or plans
        proposed together, back to the model before the user sees them, answering each
        call, up to max_plan_refusals times, and reports a valid one as round 0 while
        it waits for the user"""
        calls = getattr(state["messages"][-1], "tool_calls", [])
        if state.get("research_plan") is not None or not any(
            call["name"] == "write_research_plan" for call in calls
        ):
            return None
        if len(calls) > 1:
            return self._sent_back(
                state, calls, "Propose one plan: call write_research_plan once."
            )
        try:
            proposed = _PlanArgs.model_validate(calls[0]["args"])
        except ValidationError as error:
            return self._sent_back(
                state,
                calls,
                "\n".join(
                    f"{'.'.join(map(str, detail['loc']))}: {detail['msg']}"
                    for detail in error.errors()
                ),
            )
        if refused := self._too_many(proposed.sub_questions) or await self._left_out(
            proposed.note
        ):
            return self._sent_back(state, calls, refused)
        await _report_progress(
            ResearchPlan(sub_questions=proposed.sub_questions, note=proposed.note),
            proposed.note,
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
        """Sends started deep research into the next round while sub-questions are
        unmarked, rounds are left and it stopped at no limit"""
        plan = state.get("research_plan")
        if (
            not state.get("deep_research")
            or plan is None
            or state.get("research_limit") is not None
        ):
            return None
        marks = state.get("plan_marks", {})
        open_numbers = [
            number
            for number in range(1, len(plan["sub_questions"]) + 1)
            if str(number) not in marks
        ]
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
