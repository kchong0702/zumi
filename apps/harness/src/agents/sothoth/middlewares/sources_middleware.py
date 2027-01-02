import re
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from datetime import UTC
from typing import Any, NotRequired, override

import structlog
from langchain.agents.middleware import AgentMiddleware, AgentState, ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.infrastructure.sources import (
    CITATION,
    SourceReader,
    SourceUnreadable,
    canonical,
    fenced,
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
    thread's messages the agent started on, with those Zumi hands over with its
    task"""

    turn_message_id: NotRequired[str | None]
    """The id of the message the agent last started on"""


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


def _read_before(url: str, read: Collection[str]) -> bool:
    """Whether url's canonical address is one of read, never for an address that
    can't be read"""
    try:
        return canonical(url) in read
    except SourceUnreadable:
        return False


def _without_results(
    text: str, hits: Sequence[_Hit], dropped: Collection[int]
) -> str | None:
    """text, web_search's answer listing hits inside <web_search untrusted>, without the
    results numbered in dropped and the rest numbered again from 1; none when a result
    doesn't start where the MCP server writes it"""
    starts: list[int] = []
    for number, hit in enumerate(hits, 1):
        start = text.find(
            f"\n{number}. {hit.title}\nURL: {hit.url}\n", starts[-1] if starts else 0
        )
        if start < 0:
            return None
        starts.append(start)
    end = text.rfind("\n</web_search>")
    if end < starts[-1]:
        return None
    kept = [
        (number, text[start:stop])
        for number, (start, stop) in enumerate(zip(starts, [*starts[1:], end]), 1)
        if number not in dropped
    ]
    listed = "".join(
        f"\n{new}. {block.removeprefix(f'\n{number}. ')}"
        for new, (number, block) in enumerate(kept, 1)
    )
    return f"{text[: starts[0]]}{listed or '\nNo results.\n'}{text[end:]}"


def without_source_list(answer: str) -> str:
    """answer without the source list at its end, unless fenced code holds it"""
    listed = _LISTED.search(answer)
    if listed is None or any(
        start <= listed.start() < end for start, end in fenced(answer)
    ):
        return answer
    return answer[: listed.start()]


async def list_cited_sources(reader: SourceReader, answer: str) -> str:
    """answer with the source list at its end replaced by one of the snapshots it
    cites, in order, each with its title, address and the time the run read it"""
    text = without_source_list(answer)
    reads = {read.snapshot_id: read for read in await reader.reads()}
    listed = "".join(
        f"- {source_id}: {' '.join((read.title or '').split()) or 'untitled'}, "
        f"{read.normalized_address}, read "
        f"{read.read_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC\n"
        for source_id in dict.fromkeys(CITATION.findall(text))
        if (read := reads.get(source_id)) is not None
    )
    if not listed:
        return text
    fence = open_fence(text)
    return f"{f'{text}\n{fence}' if fence else text}{_SOURCE_LIST}{listed.rstrip()}"


def turn_answer(state: Mapping[str, Any]) -> str:
    """The text, without source lists, of every message the agent wrote since the
    message it started on"""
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
        without_source_list(message.text)
        for message in messages[start:]
        if isinstance(message, AIMessage)
    )


class UnreadSearchResultsMiddleware(AgentMiddleware[SourcesState]):
    state_schema = SourcesState

    def __init__(self, reader: SourceReader) -> None:
        """Leaves out the search results the run already read and records the rest as
        partial reads"""
        super().__init__()
        self._reader = reader
        """Reads and records the run's sources"""

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, leaving out of a web_search answer each result whose
        normalized address the run already read with a snapshot, and recording each
        result left in the ledger"""
        result = await handler(request)
        if (
            request.tool_call["name"] != "web_search"
            or not isinstance(result, ToolMessage)
            or result.status != "success"
            or not isinstance(result.artifact, dict)
        ):
            return result
        content = result.artifact.get("structured_content") or {}
        try:
            found = _Found.model_validate(content)
        except ValidationError:
            return result
        read = {read.normalized_address for read in await self._reader.reads()}
        dropped = {
            number
            for number, hit in enumerate(found.results, 1)
            if _read_before(hit.url, read)
        }
        left = (
            _without_results(result.text, found.results, dropped) if dropped else None
        )
        if left is not None:
            result = result.model_copy(
                update={
                    "content": f"{left}\nLeft out {len(dropped)} of the results: "
                    "you already read their pages in this research.",
                    "artifact": {
                        **result.artifact,
                        "structured_content": {
                            **content,
                            "results": [
                                hit
                                for number, hit in enumerate(content["results"], 1)
                                if number not in dropped
                            ],
                        },
                    },
                }
            )
        for number, hit in enumerate(found.results, 1):
            if left is not None and number in dropped:
                continue
            try:
                await self._reader.record_snippet(hit.url, hit.title, hit.text)
            except SourceUnreadable:
                structlog.stdlib.get_logger().info(
                    "a search result's address can't be read", url=hit.url
                )
        return result
