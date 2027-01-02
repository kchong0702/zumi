from functools import partial, update_wrapper
from typing import Literal

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model
from z0_guardrail import AGENT_TRUST, Origin

from src.infrastructure.sources import SourceReader, SourceUnreadable


async def _find_images(
    reader: SourceReader,
    query: str,
    library: Literal["commons", "openverse"],
    gif: bool,
) -> str:
    """Searches Wikimedia Commons or Openverse for images, such as a diagram or an
    animation, to show in a note"""
    try:
        found = await reader.find_images(library, query, gif)
    except SourceUnreadable as error:
        raise ToolException(str(error)) from error
    return AGENT_TRUST.wrap_untrusted(
        "find_images",
        "\n\n".join(
            f"image: {image.image}\ntitle: {image.title}\n"
            f"type: {image.media_type or 'not given'}\n"
            f"author: {image.author or 'not given'}\n"
            f"licence: {image.licence or 'not given'}\npage: {image.page_url}"
            for image in found
        )
        or "No images found.",
        Origin.OUTSIDE,
    )


def find_images_tool(reader: SourceReader) -> BaseTool:
    """find_images, which searches image libraries with reader"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(partial(_find_images, reader), _find_images),
        name="find_images",
        args_schema=create_model(
            "FindImagesArgs",
            __config__=ConfigDict(extra="forbid"),
            query=(str, Field(description="Keywords for the images to find")),
            library=(
                Literal["commons", "openverse"],
                Field(
                    default="commons",
                    description="Where to search: Wikimedia Commons, or Openverse, "
                    "which also covers Flickr and other open collections",
                ),
            ),
            gif=(
                bool,
                Field(default=False, description="Whether to find only GIFs"),
            ),
        ),
        handle_tool_error=True,
    )
