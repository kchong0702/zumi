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
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import AIMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime

from src.agents.prompt import read_prompt
from src.agents.sothoth.deep_research import DeepResearchState, ResearchLimit
from src.core.config import DeepResearchSettings, QuickResearchSettings

PAGE_READS = ("fetch_source", "browser_navigate")
"""The tools that read a page, each call one page read"""

WRAP_UP_TOOLS = (
    "ls",
    "read_file",
    "glob",
    "grep",
    "write_file",
    "edit_file",
    "mark_sub_question",
)
"""The tools deep research may still call once it stopped at a limit: those that
write its report into its note and mark its sub-questions"""


class ResearchLimitsState(DeepResearchState, ToolCallLimitState):
    refresh: NotRequired[str | None]
    """The snapshot a refresh run refreshes, none in a research call"""

    research_started_at: NotRequired[float | None]
    """When the research call started researching, in seconds since the epoch; for
    deep research, when the user started its plan"""

    research_tokens: NotRequired[int]
    """The tokens the agent's model calls read and wrote in the research call"""

    page_reads: NotRequired[int]
    """The page reads quick research made"""


def _quick(state: ResearchLimitsState) -> bool:
    """Whether the research call is quick research: neither deep nor a refresh"""
    return not state.get("deep_research") and state.get("refresh") is None


@cache
def _budget_prompt() -> Template:
    """What the model is told of quick research's limits"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


@cache
def _quick_stop_prompt() -> str:
    """What the model is told once quick research reached its token or time limit"""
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
        self, quick: QuickResearchSettings, deep: DeepResearchSettings
    ) -> None:
        """Stops quick research at its token, time and page read limits, and deep
        research once its plan started at its token and time limits, telling the
        client when quick research stopped at any limit"""
        super().__init__()
        self._quick_limits = quick
        """Quick research's limits"""

        self._deep_limits = deep
        """Deep research's limits"""

    def _reached(self, state: ResearchLimitsState, tokens: int) -> ResearchLimit | None:
        """The token or time limit the research call reached, having spent tokens,
        none before it reaches one; deep research reaches one only once its plan
        started, a refresh run never"""
        if state.get("refresh") is not None:
            return None
        if state.get("deep_research") and state.get("research_plan") is None:
            return None
        settings = (
            self._deep_limits if state.get("deep_research") else self._quick_limits
        )
        started = state.get("research_started_at")
        if tokens >= settings.max_tokens:
            return "tokens"
        if started is not None and time.time() - started >= settings.max_s:
            return "time"
        return None

    @override
    async def abefore_agent(
        self, state: ResearchLimitsState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with nothing spent and no limit reached"""
        return {
            "research_started_at": None,
            "research_tokens": 0,
            "page_reads": 0,
            "research_limit": None,
        }

    @override
    async def abefore_model(
        self, state: ResearchLimitsState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts the research call's clock at its first model call, or deep
        research's once its plan started"""
        if state.get("research_started_at") is not None or (
            state.get("deep_research") and state.get("research_plan") is None
        ):
            return None
        return {"research_started_at": time.time()}

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Tells quick research its limits and offers it no subagent, and tells
        research that reached its token or time limit to stop"""
        state = request.state
        prompts = []
        tools = request.tools
        if _quick(state):
            prompts.append(
                _budget_prompt().substitute(
                    max_searches=self._quick_limits.max_searches,
                    max_page_reads=self._quick_limits.max_page_reads,
                    max_tokens=self._quick_limits.max_tokens,
                    max_s=f"{self._quick_limits.max_s:g}",
                )
            )
            tools = [
                tool
                for tool in tools
                if not (isinstance(tool, BaseTool) and tool.name == "task")
            ]
        if self._reached(state, state.get("research_tokens", 0)) is not None:
            prompts.append(
                _quick_stop_prompt() if _quick(state) else _deep_stop_prompt()
            )
        if not prompts:
            return await handler(request)
        return await handler(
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

    def _blocked(
        self, state: ResearchLimitsState, calls: list[ToolCall], stopped: bool
    ) -> list[ToolMessage]:
        """A failed result for each of calls the research call's limits keep from
        running: every call, or in deep research every call but those that write its
        report, once it stopped; in quick research a task call, and each page read
        past max_page_reads"""
        quick = _quick(state)
        if stopped and quick:
            return [
                _failed(
                    call,
                    "Quick research reached its token or time limit, so no tool runs "
                    "now. Answer from what you have.",
                )
                for call in calls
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
        """Counts the model call's tokens and page reads, fails each of its tool calls
        the limits keep from running, notes the first limit the research call stopped
        at, and tells the client when quick research stopped at one with the CUSTOM
        event research_stopped_at_limit"""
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
        tokens = state.get("research_tokens", 0) + (
            messages[at].usage_metadata or {}
        ).get("total_tokens", 0)
        reached = self._reached(state, tokens)
        blocked = self._blocked(state, calls, reached is not None)
        failed = {message.tool_call_id for message in blocked}
        reads = sum(
            call["name"] in PAGE_READS and call["id"] not in failed for call in calls
        )
        limit = state.get("research_limit") or reached
        if limit is None and _quick(state):
            if (
                state.get("run_tool_call_count", {}).get("web_search", 0)
                > self._quick_limits.max_searches
            ):
                limit = "searches"
            elif any(
                call["name"] in PAGE_READS and call["id"] in failed for call in calls
            ):
                limit = "page_reads"
        if limit is not None and state.get("research_limit") is None and _quick(state):
            await adispatch_custom_event("research_stopped_at_limit", {"limit": limit})
        return {
            "research_tokens": tokens,
            "page_reads": state.get("page_reads", 0) + reads,
            "research_limit": limit,
            "messages": blocked,
        }
