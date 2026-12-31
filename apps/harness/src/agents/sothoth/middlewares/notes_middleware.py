import asyncio
from typing import Any, NotRequired, override

from langchain.agents.middleware import AgentMiddleware, AgentState
from langgraph.runtime import Runtime

from src.agents.sothoth.nodes import noted, written
from src.agents.sothoth.state import Notes, Wiki


class NotesState(AgentState):
    notes: NotRequired[Notes]
    """The pages the research call wrote so far, as they are now"""


class NotesMiddleware(AgentMiddleware[NotesState]):
    state_schema = NotesState

    def __init__(self, wiki: Wiki) -> None:
        """Keeps the pages a research call wrote to wiki in its state, as they are
        before each model call"""
        super().__init__()
        self._wiki = wiki
        """The run's wiki, whose checkout a failed save moves to its upstream"""

    @override
    async def abefore_model(
        self, state: NotesState, runtime: Runtime
    ) -> dict[str, Any] | None:
        """The pages written so far as they are now, when they changed"""
        notes = await asyncio.to_thread(
            noted,
            self._wiki["checkout"].path,
            await written(self._wiki),
            self._wiki["settings"].notes_max_chars,
            state.get("notes", {}),
        )
        return None if notes == state.get("notes") else {"notes": notes}
