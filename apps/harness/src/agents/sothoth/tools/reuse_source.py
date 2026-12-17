from datetime import UTC
from functools import partial, update_wrapper

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.numbered_lines import numbered_lines
from src.infrastructure.sources import SourceReader, SourceUnreadable


async def _reuse_source(
    reader: SourceReader,
    page_chars: int,
    listed_pages: int,
    source_id: str,
    start: int | None,
    runtime: ToolRuntime,
) -> str:
    """Reads a snapshot a wiki page or an earlier turn cites as it was fetched then,
    without the web, so you can cite it, and says when it was fetched and whether a
    later read of its address found other text; shows it whole, or a long one's pages
    with a note on each, or its lines from start"""
    try:
        read, latest = await reader.reuse(
            source_id, runtime.state["scope_id"], runtime.tool_call_id
        )
    except SourceUnreadable as error:
        raise ToolException(str(error)) from error
    fetched = read.fetched_at.astimezone(UTC)
    checked = latest.fetched_at.astimezone(UTC)
    return numbered_lines(
        "reuse_source",
        read,
        start,
        page_chars,
        listed_pages,
        f" Fetched {fetched:%Y-%m-%d %H:%M} UTC, shown as fetched then, without the "
        "web. "
        + (
            "No later read of its address is on record."
            if checked <= fetched
            else f"Its address was read again {checked:%Y-%m-%d %H:%M} UTC and its "
            "text was the same."
            if latest.source_id == read.source_id
            else f"Its address was read again {checked:%Y-%m-%d %H:%M} UTC and its "
            f"text had changed, to {latest.source_id}, so these lines may be out of "
            "date."
        ),
    )


def reuse_source_tool(
    reader: SourceReader, page_chars: int, listed_pages: int
) -> BaseTool:
    """reuse_source, which reads snapshots the run's user fetched before from the
    ledger with reader, at most page_chars characters or listed_pages pages at once"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_reuse_source, reader, page_chars, listed_pages), _reuse_source
        ),
        name="reuse_source",
        args_schema=create_model(
            "ReuseSourceArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            source_id=(
                str,
                Field(
                    pattern=r"^src_[0-9a-f]{12}$",
                    description="The snapshot's id, such as src_7f3a9c2e81b4",
                ),
            ),
            start=(
                int | None,
                Field(
                    default=None,
                    ge=1,
                    description="The first line to show, from 1, such as a page's "
                    "first line; leave it out for the whole source, or a long "
                    "source's pages with a note on each",
                ),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )
