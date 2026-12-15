import re
from collections.abc import Awaitable, Callable
from datetime import UTC
from typing import Any, NotRequired, override
from uuid import uuid4

import structlog
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.agents.learner.quizzes import WRITE_QUIZ
from src.infrastructure.sources import (
    CITATION,
    SourceReader,
    SourceUnreadable,
    fenced,
    links,
    open_fence,
)

_SOURCE_LIST = "\n\nSources, as fetched:\n"
"""What starts the list of the sources an answer cites, after it"""

_LISTED = re.compile(
    rf"\r?\n\r?\n{re.escape(_SOURCE_LIST.strip())}\r?\n- src_[0-9a-f]{{12}}: [^\n]*"
    r"(?:\n- src_[0-9a-f]{12}: [^\n]*)*\s*\Z"
)
"""A source list at the end of an answer, its lines ending in LF or CRLF"""


class SourcesState(AgentState):
    pasted_links: NotRequired[list[str]]
    """The canonical addresses of the links and uploaded files' references in the
    thread's messages that started a research call, with those Zumi hands over with
    its task"""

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


def without_source_list(answer: str) -> str:
    """answer without the source list at its end, unless fenced code holds it"""
    listed = _LISTED.search(answer)
    if listed is None or any(
        start <= listed.start() < end for start, end in fenced(answer)
    ):
        return answer
    return answer[: listed.start()]


def _answer(state: SourcesState) -> str:
    """The text, without source lists, of every message the agent wrote since the
    message that started this research call, and the citations of each quiz it
    wrote since"""
    messages = state["messages"]
    start = next(
        (
            index
            for index, message in enumerate(messages)
            if message.id == state.get("turn_message_id")
        ),
        0,
    )
    written = {
        message.tool_call_id
        for message in messages[start:]
        if isinstance(message, ToolMessage) and message.status == "success"
    }
    return "\n".join(
        [
            *(
                without_source_list(message.text)
                for message in messages[start:]
                if isinstance(message, AIMessage)
            ),
            *(
                question["citations"]
                for message in messages[start:]
                if isinstance(message, AIMessage)
                for call in message.tool_calls
                if call["name"] == WRITE_QUIZ and call["id"] in written
                for question in call["args"]["questions"]
            ),
        ]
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
        """Starts a research call, adding the links in the message that started it,
        which the user gave, to those of the thread's earlier ones"""
        message = state["messages"][-1]
        return {
            "scope_id": uuid4().hex,
            "turn_message_id": message.id,
            "pasted_links": sorted(
                {
                    *state.get("pasted_links", ()),
                    *(links(message.text) if isinstance(message, HumanMessage) else ()),
                }
            ),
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


class SourceListMiddleware(AgentMiddleware[SourcesState]):
    state_schema = SourcesState

    def __init__(self, reader: SourceReader) -> None:
        """Lists after the answer the sources it cites, with when each was fetched"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

    @override
    async def aafter_agent(
        self, state: SourcesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Replaces the source list at the end of the answer with one of the snapshots
        it cites, in order, each with its title, address and fetch time"""
        answer = state["messages"][-1]
        if not isinstance(answer, AIMessage) or not answer.text:
            return None
        text = without_source_list(answer.text)
        reads = {
            read.source_id: read for read in await self._reader.reads(state["scope_id"])
        }
        listed = "".join(
            f"- {source_id}: {' '.join((read.title or '').split()) or 'untitled'}, "
            f"{read.canonical_url}, fetched "
            f"{read.fetched_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC\n"
            for source_id in dict.fromkeys(CITATION.findall(text))
            if (read := reads.get(source_id)) is not None
        )
        fence = open_fence(text)
        closed = f"{text}\n{fence}" if fence else text
        content = f"{closed}{_SOURCE_LIST}{listed.rstrip()}" if listed else text
        if content == answer.text:
            return None
        return {"messages": [answer.model_copy(update={"content": content})]}
