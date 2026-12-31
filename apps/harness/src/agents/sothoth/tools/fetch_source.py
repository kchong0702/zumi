from collections.abc import Awaitable, Callable
from functools import partial, update_wrapper

import httpx
import structlog
from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, ValidationError, create_model

from src.agents.sothoth.tools.numbered_lines import numbered_lines
from src.clients.errors import UploadUnreadable
from src.infrastructure.sources import (
    SourceReader,
    SourceUnreadable,
    canonical,
    upload_sha256,
)

Retracted = Callable[[str], Awaitable[bool | None]]
"""Whether a DOI's paper is retracted, none when nothing records the DOI"""


async def _retraction(retracted: Retracted | None, doi: str | None) -> str:
    """What the model is told when doi's paper is retracted, nothing when it isn't or
    the lookup fails"""
    if retracted is None or doi is None:
        return ""
    try:
        if not await retracted(doi):
            return ""
    except (httpx.HTTPError, ValidationError, TimeoutError):
        structlog.stdlib.get_logger().warning("the retraction lookup failed", doi=doi)
        return ""
    return (
        f" Crossref records this paper, DOI {doi}, as retracted: say so wherever you "
        "cite it."
    )


async def _fetch_source(
    reader: SourceReader,
    page_chars: int,
    listed_pages: int,
    retracted: Retracted | None,
    url: str,
    start: int | None,
    runtime: ToolRuntime,
) -> str:
    """Reads a web page, PDF, YouTube captions, code or uploaded file into a numbered
    snapshot you can cite: whole, as its pages with notes, or its lines from start"""
    try:
        from_user = canonical(url) in runtime.state.get("pasted_links", ())
        if upload_sha256(url) is not None and not from_user:
            raise ToolException(
                f"{url} isn't a file the user gave in this conversation, so it can't be read"
            )
        read = await reader.read(url, from_user)
    except (SourceUnreadable, UploadUnreadable) as error:
        raise ToolException(str(error)) from error
    return numbered_lines(
        "fetch_source",
        read,
        start,
        page_chars,
        listed_pages,
        await _retraction(retracted, read.doi),
    )


def fetch_source_tool(
    reader: SourceReader,
    page_chars: int,
    listed_pages: int,
    retracted: Retracted | None = None,
) -> BaseTool:
    """fetch_source, which reads sources into snapshots with reader, shows at most
    page_chars characters of one, or its first listed_pages pages, at a time, and says
    when retracted finds the paper retracted"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_fetch_source, reader, page_chars, listed_pages, retracted),
            _fetch_source,
        ),
        name="fetch_source",
        args_schema=create_model(
            "FetchSourceArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            url=(
                str,
                Field(
                    description="The http or https address of the source, or "
                    "asset:<sha256> for a file the user uploaded"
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
