import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from functools import cache
from pathlib import Path
from string import Template
from typing import Annotated, Any, NotRequired, override

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    ToolCallLimitMiddleware,
)
from langchain.agents.middleware.tool_call_limit import ToolCallLimitState
from langchain.agents.middleware.types import ExtendedModelResponse, PrivateStateAttr
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from langgraph.types import Command

from src.agents.learner.quizzes import WRITE_QUIZ
from src.agents.prompt import read_prompt
from src.agents.sothoth.deep_research import (
    RESEARCHER,
    DeepResearchState,
    ResearchLimit,
)
from src.agents.sothoth.tell_earlier_answer import EarlierAnswerState
from src.agents.sothoth.tools.browser import BROWSER_TOOLS
from src.core.config import DeepResearchSettings, QuickResearchSettings, SpendSettings

PAGE_READS = ("fetch_source", "browser_navigate")
"""The tools that read a page, each call one page read"""

FILE_TOOLS = (
    "ls",
    "read_file",
    "glob",
    "grep",
    "write_file",
    "edit_file",
    "plan_note",
    "write_section",
)
"""The tools that read the wiki's files and write its notes"""

WRAP_UP_TOOLS = (*FILE_TOOLS, "mark_sub_question")
"""The tools deep research may still call once it stopped at a limit: those that
plan and write its report into its note and mark its sub-questions"""

QUICK_WRAP_UP_TOOLS = (*FILE_TOOLS, WRITE_QUIZ, "mark_quiz")
"""The tools quick research may still call once it stopped at its time or spend
limit: those that write a note and write or mark a quiz"""

SOURCE_READS = frozenset(
    {"web_search", "fetch_source", "reuse_source", "search_source", *BROWSER_TOOLS}
)
"""The tools that search for and read sources, which deep research's lead leaves to
its researchers"""


REACHED = {
    "time": "its time limit",
    "run_spend": "the user's cost limit for one run",
    "spend": "the user's daily limit",
}
"""What the model is told of the time or spend limit research reached"""


class ResearchLimitsState(DeepResearchState, ToolCallLimitState, EarlierAnswerState):
    refresh: NotRequired[str | None]
    """The source a refresh run refreshes, by its id, none in a research call"""

    page_reads: NotRequired[int]
    """The page reads quick research made"""

    research_subagents: NotRequired[int]
    """The researchers deep research started"""


def _saving(state: ResearchLimitsState) -> bool:
    """Whether the run saves an earlier answer, which only the run's cost limits"""
    return state.get("answer_to_save") is not None


def _quick(state: ResearchLimitsState) -> bool:
    """Whether the research call is quick research: neither deep, a refresh run nor a
    save of an earlier answer"""
    return (
        not state.get("deep_research")
        and state.get("refresh") is None
        and not _saving(state)
    )


@cache
def _budget_prompt() -> Template:
    """What the model is told of quick research's limits"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _quick_stop_prompt() -> Template:
    """What the model is told once quick research reached its time or spend limit"""
    return Template(
        read_prompt(Path(__file__).with_name("research_limits_middleware_stop.md"))
    )


@cache
def _save_stop_prompt() -> Template:
    """What the model is told once saving an earlier answer reached the run's limit"""
    return Template(
        read_prompt(Path(__file__).with_name("research_limits_middleware_save.md"))
    )


@cache
def _researcher_stop_prompt() -> Template:
    """What a researcher is told once deep research reached its time or spend limit"""
    return Template(
        read_prompt(
            Path(__file__).with_name("research_limits_middleware_researcher.md")
        )
    )


@cache
def _deep_stop_prompt() -> Template:
    """What the model is told once deep research reached its time or spend limit"""
    return Template(
        read_prompt(Path(__file__).with_name("research_limits_middleware_deep.md"))
    )


def _delegates(state: ResearchLimitsState) -> bool:
    """Whether the research call is deep research whose plan started, whose lead gives
    the sub-questions to researchers"""
    return bool(state.get("deep_research")) and state.get("research_plan") is not None


async def _over(
    started: float | None,
    max_s: float,
    spend: SpendSettings,
    run_spent: Callable[[], Awaitable[Decimal]],
    spent_today: Callable[[], Awaitable[Decimal]],
) -> ResearchLimit | None:
    """The limit research that started at started reached: time max_s seconds after
    it, run_spend once what run_spent says reaches the run's limit, or spend once what
    spent_today says reaches the day's; none before it reaches one"""
    if started is not None and time.time() - started >= max_s:
        return "time"
    if await run_spent() >= spend.run_limit:
        return "run_spend"
    if await spent_today() >= spend.daily_limit:
        return "spend"
    return None


def _failed(call: ToolCall, reason: str) -> ToolMessage:
    """A failed result of call that never ran, saying reason"""
    return ToolMessage(
        reason, tool_call_id=call["id"], name=call["name"], status="error"
    )


class ResearcherLimitsState(AgentState):
    research_started_at: NotRequired[float | None]
    """When the deep research job the researcher works for started researching, in
    seconds since the epoch"""

    researcher_page_reads: NotRequired[Annotated[int, PrivateStateAttr]]
    """The page reads the researcher made"""


class QuickSearchLimitMiddleware(ToolCallLimitMiddleware):
    def __init__(self, settings: QuickResearchSettings) -> None:
        """Fails each web_search call of quick research past [quick_research]
        max_searches, leaving deep research, refresh runs and saves alone"""
        super().__init__(tool_name="web_search", run_limit=settings.max_searches)

    @override
    def after_model(
        self, state: ToolCallLimitState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Counts and limits quick research's web_search calls"""
        if not _quick(state):
            return None
        return super().after_model(state, runtime)


class ResearchLimitsMiddleware(AgentMiddleware[ResearchLimitsState]):
    state_schema = ResearchLimitsState

    def __init__(
        self,
        quick: QuickResearchSettings,
        deep: DeepResearchSettings,
        spend: SpendSettings,
        run_spent: Callable[[], Awaitable[Decimal]],
        spent_today: Callable[[], Awaitable[Decimal]],
    ) -> None:
        """Stops quick research at its time and page read limits, and deep research once
        its plan started at its time limit, and both once the run's cost, what run_spent
        says, reaches run_limit or the user's spend today, what spent_today says,
        daily_limit, telling the client when quick research stopped at any limit; a save
        of an earlier answer stops only once the run's cost reaches run_limit"""
        super().__init__()
        self._quick_limits = quick
        """Quick research's limits"""

        self._deep_limits = deep
        """Deep research's limits"""

        self._spend = spend
        """The user's spend limits"""

        self._run_spent = run_spent
        """What the run cost so far"""

        self._spent_today = spent_today
        """What the user's runs cost today"""

    async def _reached(self, state: ResearchLimitsState) -> ResearchLimit | None:
        """The time or spend limit the research call reached, none before it reaches
        one; deep research reaches one only once its plan started, a save of an earlier
        answer only the run's, and a refresh run, which SourceRefreshMiddleware stops,
        none"""
        deep = state.get("deep_research")
        if state.get("refresh") is not None or (
            deep and state.get("research_plan") is None
        ):
            return None
        if _saving(state):
            over = await self._run_spent() >= self._spend.run_limit
            return "run_spend" if over else None
        return await _over(
            state.get("research_started_at"),
            self._deep_limits.max_s if deep else self._quick_limits.max_s,
            self._spend,
            self._run_spent,
            self._spent_today,
        )

    async def _flagged(
        self, state: ResearchLimitsState, limit: ResearchLimit | None
    ) -> ResearchLimit | None:
        """The first limit the research call stopped at, once it stopped at limit,
        telling the client with the CUSTOM event research_stopped_at_limit when quick
        research first stops at one"""
        if state.get("research_limit") is not None or limit is None:
            return state.get("research_limit")
        if _quick(state):
            await adispatch_custom_event("research_stopped_at_limit", {"limit": limit})
        return limit

    @override
    async def abefore_agent(
        self, state: ResearchLimitsState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with nothing spent, no researcher started and no
        limit reached, and quick research's clock"""
        return {
            "research_started_at": time.time() if _quick(state) else None,
            "page_reads": 0,
            "research_subagents": 0,
            "research_limit": None,
        }

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        """Tells quick research its limits and offers it no subagent, offers deep
        research's lead no tool that reads sources and no skill that offers one once
        its plan started, and tells research that reached its time or spend limit to
        stop, noting the limit"""
        state = request.state
        prompts = []
        tools = request.tools
        if _delegates(state):
            tools = [
                tool
                for tool in tools
                if not (isinstance(tool, BaseTool) and tool.name in SOURCE_READS)
            ]
            request = request.override(
                state={
                    **state,
                    "skills_metadata": [
                        skill
                        for skill in state.get("skills_metadata") or []
                        if not SOURCE_READS.intersection(
                            skill["metadata"].get("include_tools", "").split()
                        )
                    ],
                }
            )
        if _quick(state):
            prompts.append(
                _budget_prompt().substitute(
                    max_searches=self._quick_limits.max_searches,
                    max_page_reads=self._quick_limits.max_page_reads,
                    max_s=f"{self._quick_limits.max_s:g}",
                )
            )
            tools = [
                tool
                for tool in tools
                if not (isinstance(tool, BaseTool) and tool.name == "task")
            ]
        reached = await self._reached(state)
        if reached is not None:
            if _saving(state):
                stop = _save_stop_prompt()
            elif _quick(state):
                stop = _quick_stop_prompt()
            else:
                stop = _deep_stop_prompt()
            prompts.append(stop.substitute(limit=REACHED[reached]))
        if not prompts:
            return await handler(request.override(tools=tools))
        limit = await self._flagged(state, reached)
        response = await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        *(
                            {"type": "text", "text": f"\n\n{prompt}"}
                            for prompt in prompts
                        ),
                    ]
                ),
                tools=tools,
            )
        )
        if limit == state.get("research_limit"):
            return response
        return ExtendedModelResponse(
            model_response=response, command=Command(update={"research_limit": limit})
        )

    def _blocked(
        self,
        state: ResearchLimitsState,
        calls: list[ToolCall],
        stopped: ResearchLimit | None,
    ) -> list[ToolMessage]:
        """A failed result for each of calls the research call's limits keep from
        running: once it stopped at the time or spend limit stopped, every call but
        those that write a note and write or mark a quiz in quick research, every call
        but those that write a note in a save of an earlier answer, and every call but
        those that write its report in deep research; in quick research a task
        call, and each page read past max_page_reads; in deep research whose plan
        started a call that reads sources, a task call of a subagent but the
        researcher, and each researcher past max_subagents"""
        quick = _quick(state)
        if stopped is not None and quick:
            return [
                _failed(
                    call,
                    f"Quick research reached {REACHED[stopped]}, so this tool doesn't "
                    "run now. Answer from what you have.",
                )
                for call in calls
                if call["name"] not in QUICK_WRAP_UP_TOOLS
            ]
        if stopped is not None and _saving(state):
            return [
                _failed(
                    call,
                    f"Saving the answer reached {REACHED[stopped]}, so this tool "
                    "doesn't run now. Finish the note if you began it.",
                )
                for call in calls
                if call["name"] not in FILE_TOOLS
            ]
        if stopped is not None:
            return [
                _failed(
                    call,
                    f"Deep research reached {REACHED[stopped]}, so it researches no "
                    "more. Write your report from what you have.",
                )
                for call in calls
                if call["name"] not in WRAP_UP_TOOLS
            ]
        if _delegates(state):
            researchers = self._deep_limits.max_subagents - state.get(
                "research_subagents", 0
            )
            delegated = []
            for call in calls:
                if call["name"] in SOURCE_READS:
                    delegated.append(
                        _failed(
                            call,
                            "Deep research's lead doesn't read sources. Give each "
                            f"sub-question to a {RESEARCHER} with task, and write from "
                            "its findings.",
                        )
                    )
                elif (
                    call["name"] == "task"
                    and call["args"].get("subagent_type") != RESEARCHER
                ):
                    delegated.append(
                        _failed(
                            call,
                            "Deep research gives its sub-questions only to the "
                            f"{RESEARCHER} subagent.",
                        )
                    )
                elif call["name"] == "task":
                    if researchers <= 0:
                        delegated.append(
                            _failed(
                                call,
                                "Deep research starts at most "
                                f"{self._deep_limits.max_subagents} researchers, so "
                                "this one didn't start. Write from the findings you "
                                "have.",
                            )
                        )
                    researchers -= 1
            return delegated
        if not quick:
            return []
        left = self._quick_limits.max_page_reads - state.get("page_reads", 0)
        blocked = []
        for call in calls:
            if call["name"] == "task":
                blocked.append(
                    _failed(
                        call,
                        "Quick research has no subagents. Research the question "
                        "yourself.",
                    )
                )
            elif call["name"] in PAGE_READS:
                if left <= 0:
                    blocked.append(
                        _failed(
                            call,
                            f"Quick research reads at most "
                            f"{self._quick_limits.max_page_reads} pages, so this one wasn't "
                            "read. Answer from the pages you read, and say what you "
                            "couldn't cover.",
                        )
                    )
                left -= 1
        return blocked

    @override
    async def aafter_model(
        self, state: ResearchLimitsState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Counts the model call's page reads, fails each of its tool calls the limits
        keep from running, and notes the first limit the research call stopped at:
        deep research's time or spend limit and a save's cost limit once reached, quick
        research's once it fails a call, or its search or page read limit"""
        if state.get("refresh") is not None:
            return None
        messages = state["messages"]
        at = max(
            index
            for index, message in enumerate(messages)
            if isinstance(message, AIMessage)
        )
        answered = {
            message.tool_call_id
            for message in messages[at + 1 :]
            if isinstance(message, ToolMessage)
        }
        calls = [call for call in messages[at].tool_calls if call["id"] not in answered]
        reached = await self._reached(state)
        blocked = self._blocked(state, calls, reached)
        failed = {message.tool_call_id for message in blocked}
        reads = sum(
            call["name"] in PAGE_READS and call["id"] not in failed for call in calls
        )
        researchers = sum(
            call["name"] == "task"
            and call["args"].get("subagent_type") == RESEARCHER
            and call["id"] not in failed
            for call in calls
        )
        limit = reached if blocked or not _quick(state) else None
        if _quick(state):
            if (
                state.get("run_tool_call_count", {}).get("web_search", 0)
                > self._quick_limits.max_searches
            ):
                limit = limit or "searches"
            elif any(
                call["name"] in PAGE_READS and call["id"] in failed for call in calls
            ):
                limit = limit or "page_reads"
        return {
            "page_reads": state.get("page_reads", 0) + reads,
            "research_subagents": state.get("research_subagents", 0) + researchers,
            "research_limit": await self._flagged(state, limit),
            "messages": blocked,
        }


class ResearcherLimitsMiddleware(AgentMiddleware[ResearcherLimitsState]):
    state_schema = ResearcherLimitsState

    def __init__(
        self,
        deep: DeepResearchSettings,
        spend: SpendSettings,
        run_spent: Callable[[], Awaitable[Decimal]],
        spent_today: Callable[[], Awaitable[Decimal]],
    ) -> None:
        """Fails a researcher's page reads past [deep_research] subagent_max_page_reads,
        and every call it makes once deep research reached its time limit, the run's
        cost, what run_spent says, reaches run_limit or the user's spend today, what
        spent_today says, daily_limit, checked at its own model calls"""
        super().__init__()
        self._deep = deep
        """Deep research's limits"""

        self._spend = spend
        """The user's spend limits"""

        self._run_spent = run_spent
        """What the run cost so far"""

        self._spent_today = spent_today
        """What the user's runs cost today"""

    async def _reached(self, state: ResearcherLimitsState) -> ResearchLimit | None:
        """The time or spend limit deep research reached, none before it reaches one"""
        return await _over(
            state.get("research_started_at"),
            self._deep.max_s,
            self._spend,
            self._run_spent,
            self._spent_today,
        )

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Has the researcher return its findings once deep research reached its time
        or spend limit: tells it to, and offers it no tool and no skill, so its
        structured response's Findings is the only tool it can call"""
        reached = await self._reached(request.state)
        if reached is None:
            return await handler(request)
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {
                            "type": "text",
                            "text": "\n\n"
                            + _researcher_stop_prompt().substitute(
                                limit=REACHED[reached]
                            ),
                        },
                    ]
                ),
                tools=[],
                state={**request.state, "skills_metadata": []},
            )
        )

    @override
    async def aafter_model(
        self, state: ResearcherLimitsState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Counts the model call's page reads and fails each of its tool calls the
        limits keep from running"""
        messages = state["messages"]
        at = max(
            index
            for index, message in enumerate(messages)
            if isinstance(message, AIMessage)
        )
        answered = {
            message.tool_call_id
            for message in messages[at + 1 :]
            if isinstance(message, ToolMessage)
        }
        calls = [call for call in messages[at].tool_calls if call["id"] not in answered]
        reads = state.get("researcher_page_reads", 0)
        reached = await self._reached(state)
        if reached is not None:
            return {
                "messages": [
                    _failed(
                        call,
                        f"Deep research reached {REACHED[reached]}, so you research no "
                        "more. Return your findings now.",
                    )
                    for call in calls
                ]
            }
        blocked = []
        for call in calls:
            if call["name"] not in PAGE_READS:
                continue
            if reads >= self._deep.subagent_max_page_reads:
                blocked.append(
                    _failed(
                        call,
                        f"A researcher reads at most "
                        f"{self._deep.subagent_max_page_reads} pages, so this one "
                        "wasn't read. Return your findings from the pages you read.",
                    )
                )
            else:
                reads += 1
        return {"researcher_page_reads": reads, "messages": blocked}
