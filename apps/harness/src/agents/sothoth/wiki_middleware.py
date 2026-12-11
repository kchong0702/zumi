from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import Any, override

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
    hook_config,
)
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command

from src.agents.prompt import read_prompt
from src.agents.sothoth.untrusted import untrusted
from src.infrastructure.wiki import PagesFailedChecks


@cache
def _wiki_prompt() -> str:
    """What the model is told about the user's wiki"""
    return read_prompt(Path(__file__).with_suffix(".md"))


class WikiMiddleware(AgentMiddleware):
    def __init__(self, save: Callable[[], Awaitable[None]]) -> None:
        """Tells the model about the user's wiki, marks the wiki pages it reads untrusted
        and saves its edits with save when the agent ends, sending it back to fix pages
        that fail a check"""
        super().__init__()
        self._save = save
        """Saves the run's wiki edits"""

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Adds the wiki's prompt to the system prompt"""
        return await handler(
            request.override(
                system_message=SystemMessage(
                    content_blocks=[
                        *request.system_message.content_blocks,
                        {"type": "text", "text": f"\n\n{_wiki_prompt()}"},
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
        """Calls the tool, putting a wiki page read_file reads inside
        <read_file untrusted>"""
        result = await handler(request)
        if (
            request.tool_call["name"] == "read_file"
            and isinstance(result, ToolMessage)
            and result.status == "success"
            and isinstance(result.content, str)
            and validate_path(request.tool_call["args"]["file_path"]).startswith(
                "/wiki/"
            )
        ):
            return result.model_copy(
                update={"content": untrusted("read_file", result.content)}
            )
        return result

    @override
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Saves the run's wiki edits, or tells the model which pages fail which
        checks and sends it back to fix them"""
        try:
            await self._save()
        except PagesFailedChecks as failed:
            return {
                "messages": [
                    HumanMessage(
                        "None of your wiki edits were saved, because these pages fail "
                        f"checks:\n{failed}\nFix the pages, then end with your whole "
                        "answer again, since only your last message is kept as it."
                    )
                ],
                "jump_to": "model",
            }
        return None
