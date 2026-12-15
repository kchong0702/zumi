from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import Any, override

import structlog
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
from src.clients.errors import WikiAccessUnavailable
from src.infrastructure.wiki import PagesFailedChecks, WikiFailed

NOTES_UNSAVED = "Your notes from this answer weren't saved:"
"""What heads the line the answer ends with when the run's wiki edits couldn't be
saved"""


@cache
def _wiki_prompt() -> str:
    """What the model is told about the user's wiki"""
    return read_prompt(Path(__file__).with_suffix(".md"))


def _shows_wiki(tool: str, args: dict[str, Any]) -> bool:
    """Whether a call of the file tool named tool with args can show the text of the
    wiki's files"""
    try:
        match tool:
            case "read_file":
                return validate_path(args["file_path"]).startswith("/wiki/")
            case "grep":
                folder = validate_path(args.get("path") or "/").rstrip("/") + "/"
                return folder.startswith("/wiki/") or "/wiki/".startswith(folder)
            case _:
                return False
    except ValueError:
        return False


class UntrustedWikiMiddleware(AgentMiddleware):
    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, putting the wiki text read_file or grep shows inside
        <read_file untrusted> or <grep untrusted>"""
        result = await handler(request)
        name = request.tool_call["name"]
        if (
            isinstance(result, ToolMessage)
            and isinstance(result.content, str)
            and _shows_wiki(name, request.tool_call["args"])
        ):
            return result.model_copy(
                update={"content": untrusted(name, result.content)}
            )
        return result


class WikiMiddleware(AgentMiddleware):
    def __init__(self, save: Callable[[], Awaitable[None]]) -> None:
        """Tells the model about the user's wiki and saves its edits with save when the
        agent ends, sending it back to fix pages that fail a check"""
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
    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self, state: AgentState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Saves the run's wiki edits, or tells the model which pages fail which
        checks and sends it back to fix them, or, when saving fails, keeps the answer
        and ends it with NOTES_UNSAVED and why"""
        try:
            await self._save()
        except (WikiFailed, WikiAccessUnavailable) as failed:
            structlog.stdlib.get_logger().warning(
                "the run's wiki edits were not saved", exc_info=True
            )
            answer = state["messages"][-1]
            line = f"\n\n{NOTES_UNSAVED} {failed}"
            return {
                "messages": [
                    answer.model_copy(
                        update={
                            "content": answer.content + line
                            if isinstance(answer.content, str)
                            else [*answer.content, {"type": "text", "text": line}]
                        }
                    )
                ]
            }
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
