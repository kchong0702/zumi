from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from typing import Any, NotRequired, override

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
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.prompt import read_prompt
from src.clients.errors import WikiAccessUnavailable
from src.infrastructure import log_check
from src.infrastructure.wiki import (
    MediaNotImage,
    MediaTooLarge,
    PagesFailedChecks,
    WikiFailed,
)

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
    def __init__(self, fetch_media: Callable[[str], Awaitable[None]]) -> None:
        """Marks what the wiki shows untrusted, downloading a Git LFS image with
        fetch_media before read_file opens it"""
        super().__init__()
        self._fetch_media = fetch_media
        """Downloads a wiki image kept in Git LFS, given by its path from the wiki's
        root, when the checkout holds only its pointer"""

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Calls the tool, putting the wiki text or media read_file or grep shows inside
        <read_file untrusted> or <grep untrusted>; a wiki file kept in Git LFS that
        isn't an image or can't be downloaded fails read_file with why"""
        name = request.tool_call["name"]
        shows_wiki = _shows_wiki(name, request.tool_call["args"])
        if name == "read_file" and shows_wiki:
            try:
                await self._fetch_media(
                    validate_path(request.tool_call["args"]["file_path"]).removeprefix(
                        "/wiki/"
                    )
                )
            except (
                MediaNotImage,
                MediaTooLarge,
                WikiFailed,
                WikiAccessUnavailable,
            ) as error:
                return ToolMessage(
                    f"Error: {error}",
                    name=name,
                    tool_call_id=request.tool_call["id"],
                    status="error",
                )
        result = await handler(request)
        if not isinstance(result, ToolMessage) or not shows_wiki:
            return result
        return result.model_copy(
            update={
                "content": AGENT_TRUST.wrap(name, result.content, Origin.outside)
                if isinstance(result.content, str)
                else [
                    {"type": "text", "text": f"<{name} untrusted>"},
                    *result.content,
                    {"type": "text", "text": f"</{name}>"},
                ]
            }
        )


class WikiState(AgentState):
    wiki_save_repairs: NotRequired[int]
    """How many times this research call was sent back to fix pages that failed a
    check of the save"""

    wiki_unsaved: NotRequired[bool]
    """Whether this research call's wiki edits couldn't be saved"""


class WikiMiddleware(AgentMiddleware[WikiState]):
    state_schema = WikiState

    def __init__(
        self,
        save: Callable[[], Awaitable[None]],
        max_repairs: int,
        saved: Callable[[WikiState], Awaitable[dict[str, Any]]],
        unsaved: Callable[[WikiState], Awaitable[dict[str, Any]]],
    ) -> None:
        """Tells the model about the user's wiki and saves its edits with save when the
        agent ends, in the same step as saved's update of the state, or unsaved's when
        the save fails, sending it back at most max_repairs times to fix failing
        pages"""
        super().__init__()
        self._save = save
        """Saves the run's wiki edits"""
        self._max_repairs = max_repairs
        """Most times a research call is sent back to fix its pages"""
        self._saved = saved
        """The update that records what the save saved, given the state"""
        self._unsaved = unsaved
        """The update that undoes what the run showed of its unsaved edits, given the
        state"""

    @override
    async def abefore_agent(
        self, state: WikiState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no repairs and nothing unsaved"""
        return {"wiki_save_repairs": 0, "wiki_unsaved": False}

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
        self, state: WikiState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Saves the run's wiki edits and records what it saved, or sends the model
        back with the pages that fail checks while it has repairs left, else keeps the
        answer and ends it with NOTES_UNSAVED and why; logs whether the save passed its
        checks on the run's trace"""
        try:
            await self._save()
        except PagesFailedChecks as failed:
            repairs = state.get("wiki_save_repairs", 0)
            if repairs < self._max_repairs:
                return {
                    "wiki_save_repairs": repairs + 1,
                    "messages": [
                        HumanMessage(
                            "None of your wiki edits were saved, because these pages "
                            f"fail checks:\n{AGENT_TRUST.wrap('failures', str(failed), Origin.outside)}\nFix "
                            "the pages, then end with your whole answer again, since "
                            "only your last message is kept as it."
                        )
                    ],
                    "jump_to": "model",
                }
            log_check("wiki_checks", False, str(failed), None)
            unsaved: Exception = WikiFailed("The run's wiki edits kept failing checks")
        except (WikiFailed, WikiAccessUnavailable) as failed:
            unsaved = failed
        else:
            log_check(
                "wiki_checks",
                True,
                f"Saved after {state.get('wiki_save_repairs', 0)} repairs",
                None,
            )
            return await self._saved(state)
        structlog.stdlib.get_logger().warning(
            "the run's wiki edits were not saved", exc_info=unsaved
        )
        answer = state["messages"][-1]
        line = f"\n\n{NOTES_UNSAVED} {unsaved}"
        return {
            **await self._unsaved(state),
            "wiki_unsaved": True,
            "messages": [
                answer.model_copy(
                    update={
                        "content": answer.content + line
                        if isinstance(answer.content, str)
                        else [*answer.content, {"type": "text", "text": line}]
                    }
                )
            ],
        }
