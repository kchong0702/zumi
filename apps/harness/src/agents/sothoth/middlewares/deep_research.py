import re
from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, NotRequired, TypedDict, override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain.agents.middleware.todo import Todo
from langchain.tools import ToolRuntime
from langchain_core.messages import (
    AIMessage,
    SystemMessage,
    ToolMessage,
    get_notification_metadata,
)
from langchain_core.tools import StructuredTool
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator

from src.agents.prompt import read_prompt
from src.agents.sothoth.checks.repairs import repairing
from src.core.config import DeepResearchSettings
from src.core.wiki import wiki_writable
from src.infrastructure.wiki import Unsaved, WikiFailed

UnsavedPage = Callable[[str], Awaitable[Unsaved | None]]
"""What keeps the run from saving a page, by its path from the wiki's root, none when
nothing does; raises WikiFailed when it can't tell"""


class ResearchPlan(TypedDict):
    sub_questions: list[str]
    """What the research answers, in order"""

    note: str
    """The page of the user's wiki the report updates or creates, as its path from
    the wiki's root"""


RESEARCHER = "researcher"
"""The subagent deep research gives each sub-question of its plan to"""


class DeepResearchState(AgentState):
    deep_research: NotRequired[bool]
    """Whether the user asked for deep research, which the agent must then plan"""

    research_plan: NotRequired[ResearchPlan | None]
    """The plan the user started, none before they do"""


class _PlanArgs(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    sub_questions: list[str]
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


@cache
def discarded() -> str:
    """The research agent's answer when the user discards its plan"""
    return read_prompt(
        Path(__file__).parents[1] / "prompts/middlewares/deep_research_discarded.md"
    )


@cache
def todos_prompt() -> str:
    """What the model is told about its todos"""
    return read_prompt(Path(__file__).parents[1] / "prompts/middlewares/write_todos.md")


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


class DeepResearchMiddleware(AgentMiddleware[DeepResearchState]):
    state_schema = DeepResearchState

    def __init__(
        self, settings: DeepResearchSettings, unsaved: UnsavedPage | None
    ) -> None:
        """Makes deep research propose a plan of at most max_subagents sub-questions
        that become its todos once the user starts it and, in a run with the wiki,
        write the report into the plan's note, which nothing told by unsaved may keep
        from being saved"""
        super().__init__()
        self._settings = settings
        """How many sub-questions a plan has at most"""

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
                args_schema=create_model(
                    "ResearchPlanArgs",
                    __base__=_PlanArgs,
                    sub_questions=(
                        list[str],
                        Field(
                            min_length=1,
                            max_length=settings.max_subagents,
                            description=_PlanArgs.model_fields[
                                "sub_questions"
                            ].description,
                        ),
                    ),
                ),
            ),
        ]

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
        """write_research_plan, which runs once the user starts the plan, makes its
        sub-questions the todos, and fails when the run can't save a report written
        into its note"""
        if refused := await self._left_out(note):
            return ToolMessage(
                refused,
                tool_call_id=runtime.tool_call_id,
                name="write_research_plan",
                status="error",
            )
        return Command(
            update={
                "research_plan": ResearchPlan(sub_questions=sub_questions, note=note),
                "todos": [
                    Todo(content=question, status="pending")
                    for question in sub_questions
                ],
                "messages": [
                    ToolMessage(
                        "The user started the plan. Its sub-questions are your todos.",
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
        """In deep research, adds its prompt and offers write_research_plan until the
        plan starts; offers it never otherwise"""
        tools = [tool for tool in request.tools if tool not in self.tools]
        if not request.state.get("deep_research"):
            return await handler(request.override(tools=tools))
        system_message = SystemMessage(
            content_blocks=[
                *request.system_message.content_blocks,
                {
                    "type": "text",
                    "text": "\n\n"
                    + _deep_research_prompt().substitute(
                        max_subagents=self._settings.max_subagents,
                        tasks_per_sub_question=self._settings.tasks_per_sub_question,
                    ),
                },
            ]
        )
        plan: ResearchPlan | None = request.state.get("research_plan")
        if plan is None:
            return await handler(
                request.override(
                    system_message=system_message, tools=[*tools, *self.tools]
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
            request.override(system_message=system_message, tools=tools)
        )

    @override
    async def abefore_agent(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no plan, unless it was sent back to fix its
        work"""
        return None if repairing(state) else {"research_plan": None}

    @override
    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: DeepResearchState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Ends the research call when the user turned the plan down"""
        last = state["messages"][-1]
        decided = get_notification_metadata(last)
        if (
            isinstance(last, ToolMessage)
            and last.name == "write_research_plan"
            and decided is not None
            and decided["source"] == "hitl_interrupt_decision"
            and decided["data"]["decision"] == "reject"
        ):
            return {"messages": [AIMessage(discarded())], "jump_to": "end"}
        return None
