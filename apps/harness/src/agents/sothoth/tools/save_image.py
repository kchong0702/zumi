from functools import partial, update_wrapper
from typing import Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.untrusted import untrusted
from src.infrastructure.sources import SourceReader, SourceUnreadable, source_line


async def _save_image(
    reader: SourceReader,
    library: Literal["commons", "openverse"],
    image: str,
    runtime: ToolRuntime,
) -> str:
    """Saves an image find_images found into the wiki, recording where it came from,
    and gives the two lines that show it in a note"""
    try:
        read, path = await reader.save_image(
            library, image, runtime.state["scope_id"], runtime.tool_call_id
        )
    except SourceUnreadable as error:
        raise ToolException(str(error)) from error
    return (
        f"Saved {path.parent.name}/{path.name}. Show it in a note with the two lines "
        "inside the tag below, as they are, the second right under the first:\n"
        + untrusted("save_image", f"![[{path.name}]]\n{source_line(read)}")
    )


def save_image_tool(reader: SourceReader) -> BaseTool:
    """save_image, which saves images into the wiki with reader"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(partial(_save_image, reader), _save_image),
        name="save_image",
        args_schema=create_model(
            "SaveImageArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            library=(
                Literal["commons", "openverse"],
                Field(description="The library find_images found it in"),
            ),
            image=(
                str,
                Field(description="Its image, as find_images listed it"),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
        handle_tool_error=True,
    )
