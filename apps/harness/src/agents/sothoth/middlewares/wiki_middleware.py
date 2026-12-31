from collections.abc import Awaitable, Callable
from typing import Any, NotRequired, override

import structlog
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    hook_config,
)
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime
from z0_guardrail import untrusted

from src.clients.errors import WikiAccessUnavailable
from src.infrastructure import log_check
from src.infrastructure.wiki import (
    PagesFailedChecks,
    WikiFailed,
)

NOTES_UNSAVED = "Your notes from this answer weren't saved:"
"""What heads the line the answer ends with when the run's wiki edits couldn't be
saved"""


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
                            f"fail checks:\n{untrusted('failures', str(failed))}\nFix "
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
