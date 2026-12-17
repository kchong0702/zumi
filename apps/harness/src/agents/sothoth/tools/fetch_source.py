from functools import partial, update_wrapper

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.numbered_lines import numbered_lines
from src.clients.errors import UploadUnreadable
from src.infrastructure.sources import (
    SourceReader,
    SourceUnreadable,
    canonical,
    upload_sha256,
)


async def _fetch_source(
    reader: SourceReader,
    page_chars: int,
    listed_pages: int,
    url: str,
    start: int | None,
    runtime: ToolRuntime,
) -> str:
    """Reads a web page, PDF, YouTube video's captions, code file or a file the user
    uploaded into a numbered snapshot you can cite, and shows it whole, or a long one's
    pages with a note on each, or its lines from start"""
    try:
        from_user = canonical(url) in runtime.state.get("pasted_links", ())
        if upload_sha256(url) is not None and not from_user:
            raise ToolException(
                f"{url} isn't a file the user gave in this conversation, so it can't be read"
            )
        read = await reader.read(
            url, runtime.state["scope_id"], runtime.tool_call_id, from_user
        )
    except (SourceUnreadable, UploadUnreadable) as error:
        raise ToolException(str(error)) from error
    return numbered_lines("fetch_source", read, start, page_chars, listed_pages, "")


def fetch_source_tool(
    reader: SourceReader, page_chars: int, listed_pages: int
) -> BaseTool:
    """fetch_source, which reads sources into snapshots with reader and shows at most
    page_chars characters of one, or its first listed_pages pages, at a time"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_fetch_source, reader, page_chars, listed_pages), _fetch_source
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
