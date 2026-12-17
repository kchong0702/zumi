import asyncio
from functools import partial, update_wrapper

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.untrusted import untrusted
from src.infrastructure.sources import SourceReader, best_passages


async def _search_source(
    reader: SourceReader,
    passage_chars: int,
    limit: int,
    source_id: str,
    query: str,
    runtime: ToolRuntime,
) -> str:
    """Finds the passages of a snapshot this research read that best match any word of
    query, ranked by BM25, and shows their numbered lines, which you can cite"""
    read = next(
        (
            read
            for read in await reader.reads(runtime.state["scope_id"])
            if read.source_id == source_id
        ),
        None,
    )
    if read is None or read.text is None:
        raise ToolException(
            f"{source_id} isn't a snapshot this research read, so read it with "
            "fetch_source or reuse_source first"
        )
    lines = read.text.split("\n")
    found = await asyncio.to_thread(best_passages, lines, query, passage_chars, limit)
    if not found:
        return f"No line of {source_id} has any word of {query!r}."
    return (
        f"Source {source_id}, the {len(found)} passages that best match, best first. "
        f"Cite one line as [{source_id}:12] and several as [{source_id}:12-14].\n"
        + untrusted(
            "search_source",
            "\n\n".join(
                "\n".join(
                    f"[{number}] {line}"
                    if len(line) <= passage_chars
                    else f"[{number}] {line[:passage_chars]} (cut: the line has "
                    f"{len(line)} characters)"
                    for number, line in enumerate(lines[start - 1 : end], start=start)
                )
                for start, end in found
            ),
        )
    )


def search_source_tool(
    reader: SourceReader, passage_chars: int, limit: int
) -> BaseTool:
    """search_source, which finds the best passages of at most passage_chars characters,
    at most limit, in a snapshot the research call read with reader"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_search_source, reader, passage_chars, limit), _search_source
        ),
        name="search_source",
        args_schema=create_model(
            "SearchSourceArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            source_id=(
                str,
                Field(
                    pattern=r"^src_[0-9a-f]{12}$",
                    description="The snapshot's id, such as src_7f3a9c2e81b4",
                ),
            ),
            query=(
                str,
                Field(
                    min_length=1,
                    description="The words to look for, such as a term or a name",
                ),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )
