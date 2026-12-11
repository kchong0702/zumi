from functools import partial, update_wrapper

import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.untrusted import untrusted
from src.infrastructure.sources import SourceReader, SourceUnreadable, canonical


def fetch_source_error(error: Exception, request: ToolCallRequest) -> str:
    """The text a failed fetch_source call answers with: why the source couldn't be
    read, or only the error's type for an unexpected one, which it logs"""
    if isinstance(error, SourceUnreadable | ToolException):
        return str(error)
    structlog.stdlib.get_logger().warning("fetch_source failed", exc_info=error)
    return f"fetch_source could not read the source: {type(error).__name__}"


async def _fetch_source(
    reader: SourceReader, page_chars: int, url: str, start: int, runtime: ToolRuntime
) -> str:
    """Reads a web page, PDF, YouTube video's captions or code file into a numbered
    snapshot you can cite, and shows its lines from start"""
    earlier_calls = {
        message.tool_call_id
        for message in runtime.state["messages"]
        if isinstance(message, ToolMessage) and message.name == "fetch_source"
    }
    from_user = canonical(url) in runtime.state.get("pasted_links", ())
    read = await reader.read(url, runtime.tool_call_id, earlier_calls, from_user)
    lines = (read.text or "").split("\n")
    if start > len(lines):
        raise ToolException(f"{read.source_id} has only {len(lines)} lines")
    end = start
    shown = len(lines[start - 1])
    while end < len(lines) and shown + len(lines[end]) <= page_chars:
        shown += len(lines[end])
        end += 1
    rest = (
        f" Call fetch_source again with start {end + 1} for the rest."
        if end < len(lines)
        else ""
    )
    return (
        f"Source {read.source_id}, lines {start} to {end} of {len(lines)}. Cite one "
        f"line as [{read.source_id}:12] and several as [{read.source_id}:12-14].{rest}\n"
        + untrusted(
            "fetch_source",
            f"Title: {read.title or 'none'}\nURL: {read.canonical_url}\n"
            + "\n".join(
                f"[{number}] {line}"
                if len(line) <= page_chars
                else f"[{number}] {line[:page_chars]} (cut: the line has {len(line)} "
                "characters)"
                for number, line in enumerate(lines[start - 1 : end], start=start)
            ),
        )
    )


def fetch_source_tool(reader: SourceReader, page_chars: int) -> BaseTool:
    """fetch_source, which reads sources into snapshots with reader and shows at most
    page_chars characters of one at a time"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_fetch_source, reader, page_chars), _fetch_source
        ),
        name="fetch_source",
        args_schema=create_model(
            "FetchSourceArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            url=(str, Field(description="The http or https address of the source")),
            start=(
                int,
                Field(default=1, ge=1, description="The first line to show, from 1"),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
    )
