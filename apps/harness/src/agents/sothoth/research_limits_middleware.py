import time
from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from string import Template
from typing import Any, NotRequired, override

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    ToolCallLimitMiddleware,
)
from langchain.agents.middleware.tool_call_limit import ToolCallLimitState
from langchain.agents.middleware.types import ExtendedModelResponse
from langchain_core.callbacks import (
    UsageMetadataCallbackHandler,
    adispatch_custom_event,
)
from langchain_core.messages import AIMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime
from langgraph.types import Command

from src.agents.learner.quizzes import WRITE_QUIZ
from src.agents.prompt import read_prompt
from src.agents.sothoth.deep_research import DeepResearchState, ResearchLimit
from src.agents.sothoth.tell_earlier_answer import EarlierAnswerState
from src.core.config import DeepResearchSettings, QuickResearchSettings

PAGE_READS = ("fetch_source", "browser_navigate")
"""The tools that read a page, each call one page read"""

FILE_TOOLS = ("ls", "read_file", "glob", "grep", "write_file", "edit_file")
"""The tools that read and write the wiki's files"""

WRAP_UP_TOOLS = (*FILE_TOOLS, "mark_sub_question")
"""The tools deep research may still call once it stopped at a limit: those that
write its report into its note and mark its sub-questions"""

QUICK_WRAP_UP_TOOLS = (*FILE_TOOLS, WRITE_QUIZ, "mark_quiz")
"""The tools quick research may still call once it stopped at its time limit: those
that write a note and write or mark a quiz"""


class ResearchLimitsState(DeepResearchState, ToolCallLimitState, EarlierAnswerState):
    refresh: NotRequired[str | None]
    """The snapshot a refresh run refreshes, none in a research call"""

    research_tokens: NotRequired[int]
    """The tokens every model call under the research call read and wrote, its
    subagents' included"""

    page_reads: NotRequired[int]
    """The page reads quick research made"""


def _unlimited(state: ResearchLimitsState) -> bool:
    """Whether the run has no research limits: a refresh run, or a save of an earlier
    answer"""
    return state.get("refresh") is not None or state.get("answer_to_save") is not None


def _quick(state: ResearchLimitsState) -> bool:
    """Whether the research call is quick research: neither deep nor unlimited"""
    return not state.get("deep_research") and not _unlimited(state)


@cache
def _budget_prompt() -> Template:
    """What the model is told of quick research's limits"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _quick_stop_prompt() -> str:
    """What the model is told once quick research reached its time limit"""
    return read_prompt(Path(__file__).with_name("research_limits_middleware_stop.md"))


@cache
def _deep_stop_prompt() -> str:
    """What the model is told once deep research reached its token or time limit"""
    return read_prompt(Path(__file__).with_name("research_limits_middleware_deep.md"))


def _failed(call: ToolCall, reason: str) -> ToolMessage:
    """A failed result of call that never ran, saying reason"""
    return ToolMessage(
        reason, tool_call_id=call["id"], name=call["name"], status="error"
    )


class QuickSearchLimitMiddleware(ToolCallLimitMiddleware):
    def __init__(self, settings: QuickResearchSettings) -> None:
        """Fails each web_search call of quick research past [quick_research]
        max_searches, leaving deep research and refresh runs alone"""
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
        usage: UsageMetadataCallbackHandler,
    ) -> None:
        """Stops quick research at its time and page read limits, and deep research
        once its plan started at its token and time limits, counting the research
        call's tokens with usage, which the graph's runs give every model call under
        them, and tells the client when quick research stopped at any limit"""
        super().__init__()
        self._quick_limits = quick
        """Quick research's limits"""

        self._deep_limits = deep
        """Deep research's limits"""

        self._usage = usage
        """Counts the tokens of every model call under the graph's runs"""

        self._counted = 0
        """The tokens of usage a research call's count already has"""

    def _uncounted(self) -> int:
        """The tokens usage counted that no research call's count has yet"""
        return (
            sum(usage["total_tokens"] for usage in self._usage.usage_metadata.values())
            - self._counted
        )

    def _reached(self, state: ResearchLimitsState, tokens: int) -> ResearchLimit | None:
        """The limit the research call reached, having spent tokens, none before it
        reaches one: deep research's token or time limit once its plan started, quick
        research's time limit, never one in a run with no research limits"""
        deep = state.get("deep_research")
        if _unlimited(state) or (deep and state.get("research_plan") is None):
            return None
        if deep and tokens >= self._deep_limits.max_tokens:
            return "tokens"
        started = state.get("research_started_at")
        max_s = self._deep_limits.max_s if deep else self._quick_limits.max_s
        if started is not None and time.time() - started >= max_s:
            return "time"
        return None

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
        """Starts a research call with nothing spent and no limit reached, and quick
        research's clock"""
        return {
            "research_started_at": time.time() if _quick(state) else None,
            "research_tokens": 0,
            "page_reads": 0,
            "research_limit": None,
        }

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | ExtendedModelResponse:
        """Tells quick research its limits and offers it no subagent, and tells
        research that reached its time limit, or deep research its token limit, to
        stop, noting the limit"""
        state = request.state
        prompts = []
        tools = request.tools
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
        reached = self._reached(
            state, state.get("research_tokens", 0) + self._uncounted()
        )
        if reached is not None:
            prompts.append(
                _quick_stop_prompt() if _quick(state) else _deep_stop_prompt()
            )
        if not prompts:
            return await handler(request)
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
        self, state: ResearchLimitsState, calls: list[ToolCall], stopped: bool
    ) -> list[ToolMessage]:
        """A failed result for each of calls the research call's limits keep from
        running: once it stopped, every call but those that write a note and write or
        mark a quiz in quick research, and every call but those that write its report
        in deep research; in quick research a task call, and each page read past
        max_page_reads"""
        quick = _quick(state)
        if stopped and quick:
            return [
                _failed(
                    call,
                    "Quick research reached its time limit, so this tool doesn't run "
                    "now. Answer from what you have.",
                )
                for call in calls
                if call["name"] not in QUICK_WRAP_UP_TOOLS
            ]
        if stopped:
            return [
                _failed(
                    call,
                    "Deep research reached its token or time limit, so it researches "
                    "no more. Write your report from what you have.",
                )
                for call in calls
                if call["name"] not in WRAP_UP_TOOLS
            ]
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
        """Counts the tokens model calls spent since the last count and the model
        call's page reads, fails each of its tool calls
        the limits keep from running, and notes the first limit the research call
        stopped at: deep research's token or time limit once reached, quick
        research's time limit once it fails a call, or its search or page read
        limit"""
        if _unlimited(state):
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
        uncounted = self._uncounted()
        self._counted += uncounted
        tokens = state.get("research_tokens", 0) + uncounted
        reached = self._reached(state, tokens)
        blocked = self._blocked(state, calls, reached is not None)
        failed = {message.tool_call_id for message in blocked}
        reads = sum(
            call["name"] in PAGE_READS and call["id"] not in failed for call in calls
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
            "research_tokens": tokens,
            "page_reads": state.get("page_reads", 0) + reads,
            "research_limit": await self._flagged(state, limit),
            "messages": blocked,
        }
