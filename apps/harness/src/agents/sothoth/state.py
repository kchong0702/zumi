from collections.abc import Awaitable, Callable
from typing import Annotated, Any, NotRequired

from deepagents.graph import DeepAgentState
from deepagents.middleware.filesystem import FilesystemState
from deepagents.middleware.summarization import SummarizationEvent
from typing_extensions import TypedDict

from src.agents.sothoth.middlewares.source_refresh_middleware import (
    SourceRefresh,
)
from src.agents.sothoth.tools import NotePlan, merged_plans
from src.core.config import WikiSettings
from src.infrastructure.wiki import (
    Checkout,
)

Notes = dict[str, list[str] | None]
"""Each wiki page a research call wrote that is still there, by its path from the
wiki's root, as its sentences, or None when it doesn't fit"""


class PrivateAgentState(TypedDict):
    _summarization_event: NotRequired[SummarizationEvent | None]
    """deepagents' summary of the conversation's older messages"""

    _summarization_session_id: NotRequired[str | None]
    """Names the file under /conversation_history/ the summarized messages are in"""

    thread_tool_call_count: NotRequired[dict[str, int]]
    """The calls of each limited tool since the user's message"""


class SothothAgentState(DeepAgentState, PrivateAgentState):
    note_plans: Annotated[NotRequired[dict[str, NotePlan]], merged_plans]
    """The plan of each wiki page this research call writes, by its path from the
    wiki's root"""


class SothothState(FilesystemState, PrivateAgentState):
    skills_metadata: NotRequired[Any]
    deep_research: NotRequired[bool]
    research_plan: NotRequired[Any]
    refresh: NotRequired[str | None]
    source_refresh: NotRequired[SourceRefresh | None]
    answer_to_save: NotRequired[str | None]
    subject: NotRequired[Any]
    open_note: NotRequired[str | None]
    pasted_links: NotRequired[list[str]]
    turn_message_id: NotRequired[str | None]
    answered_in_code: NotRequired[bool]
    todos: NotRequired[Any]
    found_lines: NotRequired[list[str]]
    note_plans: NotRequired[Any]

    notes: NotRequired[Notes]
    """The pages the research call wrote, as its save left them"""

    saved_notes: NotRequired[Notes]
    """The notes as the thread's last save of the wiki left them"""

    repairs: NotRequired[int]
    """How many times the research call was sent back to fix its work"""


class Wiki(TypedDict):
    checkout: Checkout
    """The run's checkout of the user's wiki"""

    settings: WikiSettings
    """How git runs on the wiki"""

    save: Callable[[], Awaitable[None]]
    """Saves the run's wiki edits"""
