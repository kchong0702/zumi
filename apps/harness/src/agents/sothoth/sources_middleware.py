from collections.abc import Awaitable, Callable
from typing import Any, NotRequired, override
from uuid import uuid4

import structlog
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.infrastructure.sources import SourceReader, SourceUnreadable, links


class SourcesState(AgentState):
    pasted_links: NotRequired[list[str]]
    """The canonical addresses of the links in the message that started the run"""

    turn_message_id: NotRequired[str | None]
    """The id of the message that started the research call"""

    scope_id: NotRequired[str]
    """The research call: a new id each time the agent starts on a message, which a
    resumed run keeps and the task subagent is given"""


class _Hit(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    title: str
    """The result's title"""

    url: str
    """The result's address"""

    text: str
    """The result's snippet or page text"""


class _Found(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    results: list[_Hit] = Field(default_factory=list)
    """What the search found"""


def _answer(state: SourcesState) -> str:
    """The text of every message the agent wrote since the message that started this
    research call, the answers a check sent back included"""
    messages = state["messages"]
    start = next(
        (
            index
            for index, message in enumerate(messages)
            if message.id == state.get("turn_message_id")
        ),
        0,
    )
    return "\n".join(
        message.text for message in messages[start:] if isinstance(message, AIMessage)
    )


class SnippetsMiddleware(AgentMiddleware[SourcesState]):
    state_schema = SourcesState

    def __init__(self, reader: SourceReader) -> None:
        """Records search results as partial reads"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, recording each web_search result in the ledger"""
        result = await handler(request)
        if (
            request.tool_call["name"] != "web_search"
            or not isinstance(result, ToolMessage)
            or result.status != "success"
            or not isinstance(result.artifact, dict)
        ):
            return result
        try:
            found = _Found.model_validate(
                result.artifact.get("structured_content") or {}
            )
        except ValidationError:
            return result
        for hit in found.results:
            try:
                await self._reader.record_snippet(
                    request.state["scope_id"],
                    result.tool_call_id,
                    hit.url,
                    hit.title,
                    hit.text,
                )
            except SourceUnreadable:
                structlog.stdlib.get_logger().info(
                    "a search result's address can't be read", url=hit.url
                )
        return result


class SourcesMiddleware(AgentMiddleware[SourcesState]):
    state_schema = SourcesState

    def __init__(self, reader: SourceReader) -> None:
        """Notes the user's links and takes the snapshots the agent read but left
        uncited out of the wiki when it ends"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

    @override
    async def abefore_agent(
        self, state: SourcesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call, noting the links in the message that started it,
        which the user gave"""
        message = state["messages"][-1]
        return {
            "scope_id": uuid4().hex,
            "turn_message_id": message.id,
            "pasted_links": sorted(links(message.text))
            if isinstance(message, HumanMessage)
            else [],
        }

    @override
    async def aafter_agent(
        self, state: SourcesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Leaves in the wiki only the snapshots this research call wrote that its
        answer or the wiki's pages cite"""
        await self._reader.keep_cited_snapshots(state["scope_id"], _answer(state))
        return None


class UncitedReadsMiddleware(AgentMiddleware[SourcesState]):
    state_schema = SourcesState

    def __init__(self, reader: SourceReader) -> None:
        """Drops the ledger's text of the reads the agent left uncited when it ends"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

    @override
    async def aafter_agent(
        self, state: SourcesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Drops the text of the reads this research call made that its answer and the
        wiki's pages leave uncited"""
        await self._reader.drop_uncited(state["scope_id"], _answer(state))
        return None
