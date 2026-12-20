import asyncio
from collections.abc import Mapping
from itertools import pairwise
from pathlib import Path
from typing import Any, NotRequired, override

from deepagents.backends.utils import validate_path
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime

from src.infrastructure.sources import claims


class NotesState(AgentState):
    notes: NotRequired[dict[str, list[str] | None]]
    """Each wiki page this research call wrote that is still there, by its path from
    the wiki's root, as its sentences, or None when it doesn't fit"""

    saved_notes: NotRequired[dict[str, list[str] | None]]
    """The notes as the thread's last save of the wiki left them"""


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
    ) -> dict[str, list[str] | None]:
        """Each of pages and of notes that is still a file as it is in the checkout
        now, cut after each sentence and fenced code block as the completion gate
        splits an answer unless notes hold it so already, each that doesn't fit in
        max_chars with those before it as None"""
        kept: dict[str, list[str] | None] = {}
        size = 0
        for page in [*notes, *sorted(pages - notes.keys())]:
            if not (self._wiki / page).is_file():
                continue
            text = (self._wiki / page).read_bytes().decode(errors="replace")
            fits = size + len(text) <= self._max_chars
            shown = notes.get(page)
            kept[page] = (
                None
                if not fits
                else shown
                if shown is not None and "".join(shown) == text
                else [
                    text[start:end]
                    for start, end in pairwise(
                        [0, *(claim.end for claim in claims(text)), len(text)]
                    )
                    if end > start
                ]
            )
            size += len(text) if fits else 0
        return kept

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
        """Keeps the notes' pages and those the last model turn's write_file,
        edit_file and write_section calls wrote as they are now"""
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
        notes = state.get("notes", {})
        kept = await asyncio.to_thread(
            self._kept,
            notes,
            {
                path.removeprefix("/wiki/")
                for call in messages[turn].tool_calls
                if call["id"] in succeeded
                and call["name"] in ("write_file", "edit_file")
                and (path := validate_path(call["args"]["file_path"])).startswith(
                    "/wiki/"
                )
                and path.endswith(".md")
            }
            | {
                call["args"]["path"]
                for call in messages[turn].tool_calls
                if call["id"] in succeeded and call["name"] == "write_section"
            },
        )
        return {"notes": kept} if kept != notes else None

    async def shown(self, state: Mapping[str, Any], pages: set[str]) -> dict[str, Any]:
        """The update that adds pages to the notes in state as they are now"""
        notes = state.get("notes", {})
        return {"notes": await asyncio.to_thread(self._kept, notes, pages)}

    async def saved(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """The update that keeps each page of the notes in state as the wiki's save
        left it, as the notes and as the saved notes"""
        notes = state.get("notes", {})
        kept = await asyncio.to_thread(self._kept, notes, set(notes))
        return {"notes": kept, "saved_notes": kept}

    async def unsaved(self, state: Mapping[str, Any]) -> dict[str, Any]:
        """The update that shows the notes as the thread's last save left them"""
        return {"notes": state.get("saved_notes", {})}
