from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import Any, override

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
)
from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.types import Command

from src.agents.prompt import read_prompt
from src.infrastructure.sources import CITATION, SOURCES


@cache
def _wiki_first_prompt() -> str:
    """What the model is told about reading the wiki and the lines the user wrote"""
    return read_prompt(Path(__file__).with_suffix(".md"))


def _ranges(numbers: list[int]) -> str:
    """numbers, in order, with each run of consecutive ones written first-last"""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and runs[-1][-1] == number - 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    return ", ".join(
        str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}" for run in runs
    )


class WikiFirstMiddleware(AgentMiddleware):
    def __init__(
        self, user_lines: Callable[[str], Awaitable[list[tuple[int, str]]]]
    ) -> None:
        """Tells the model to read the wiki first and only add blocks to a page the user
        wrote in, and lists the lines user_lines finds the user wrote after each wiki
        page read_file shows"""
        super().__init__()
        self._user_lines = user_lines
        """The numbers and text of the lines the user wrote in a page, given by its path
        from the wiki's root"""

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Adds the prompt about reading the wiki to the system prompt"""
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{_wiki_first_prompt()}"},
                    ]
                )
            )
        )

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, adding after a wiki page outside sources/ that read_file shows
        which of its lines the user wrote and which of those cite no source"""
        result = await handler(request)
        if (
            request.tool_call["name"] != "read_file"
            or not isinstance(result, ToolMessage)
            or not isinstance(result.content, str)
        ):
            return result
        try:
            path = validate_path(request.tool_call["args"].get("file_path", ""))
        except ValueError:
            return result
        page = path.removeprefix("/wiki/")
        if page == path or page.split("/")[0] == SOURCES:
            return result
        wrote = await self._user_lines(page)
        if not wrote:
            return result
        uncited = [number for number, line in wrote if not CITATION.search(line)]
        return result.model_copy(
            update={
                "content": f"{result.content}\n\nLines the user wrote: "
                f"{_ranges([number for number, _ in wrote])}. Only add new blocks to "
                "this page."
                + (
                    f"\nFrom you, the user's own notes, citing no source: "
                    f"{_ranges(uncited)}."
                    if uncited
                    else ""
                )
            }
        )
