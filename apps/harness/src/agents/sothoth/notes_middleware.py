from pathlib import Path
from typing import Any, NotRequired, override

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime

from src.infrastructure.sources import claims


def _sentences(text: str) -> list[str]:
    """text cut after each sentence and fenced code block, split as the completion gate
    splits an answer, into pieces that join back into text"""
    ends = [claim.end for claim in claims(text)]
    if not ends or ends[-1] < len(text):
        ends.append(len(text))
    return [text[start:end] for start, end in zip([0, *ends], ends) if end > start]


def _page(path: str) -> str | None:
    """The wiki page a file tool's valid path names, by its path from the wiki's root,
    None when it names no markdown file in /wiki/"""
    valid = validate_path(path)
    page = valid.removeprefix("/wiki/")
    return page if page != valid and page.endswith(".md") else None


class NotesState(AgentState):
    notes: NotRequired[dict[str, list[str] | None]]
    """Each wiki page this research call wrote that is still there, by its path from
    the wiki's root, as its sentences, or None when it doesn't fit"""


class NotesMiddleware(AgentMiddleware[NotesState]):
    state_schema = NotesState

    def __init__(self, wiki: Path, max_chars: int) -> None:
        """Keeps each page a research call writes in the checkout at wiki in its state,
        sentence by sentence, up to max_chars characters in all"""
        super().__init__()
        self._wiki = wiki
        """The run's checkout of the user's wiki"""
        self._max_chars = max_chars
        """Most characters of the pages the notes show"""

    def _kept(
        self, notes: dict[str, list[str] | None], pages: set[str]
    ) -> dict[str, Any]:
        """The update that puts each of pages and of notes that is still a file into
        notes as it is in the checkout now, each that doesn't fit in max_chars with
        those before it as None, empty when none changed"""
        kept: dict[str, list[str] | None] = {}
        size = 0
        for page in [*notes, *sorted(pages - notes.keys())]:
            if not (self._wiki / page).is_file():
                continue
            text = (self._wiki / page).read_bytes().decode(errors="replace")
            fits = size + len(text) <= self._max_chars
            kept[page] = _sentences(text) if fits else None
            size += len(text) if fits else 0
        return {"notes": kept} if kept != notes else {}

    @override
    async def abefore_agent(
        self, state: NotesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Starts a research call with no pages"""
        return {"notes": {}}

    @override
    async def abefore_model(
        self, state: NotesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Keeps the pages the last model turn's write_file and edit_file calls wrote"""
        messages = state["messages"]
        turn = next(
            (
                index
                for index in range(len(messages) - 1, -1, -1)
                if isinstance(messages[index], AIMessage)
            ),
            None,
        )
        if turn is None:
            return None
        succeeded = {
            message.tool_call_id
            for message in messages[turn + 1 :]
            if isinstance(message, ToolMessage) and message.status == "success"
        }
        return (
            self._kept(
                state.get("notes", {}),
                {
                    page
                    for call in messages[turn].tool_calls
                    if call["id"] in succeeded
                    and call["name"] in ("write_file", "edit_file")
                    and (page := _page(call["args"]["file_path"])) is not None
                },
            )
            or None
        )

    @override
    async def aafter_agent(
        self, state: NotesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """Keeps each page as the wiki's save left it"""
        notes = state.get("notes", {})
        return self._kept(notes, set(notes)) or None
