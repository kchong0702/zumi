from enum import StrEnum


class RunStatus(StrEnum):
    running = "running"
    """The run is recording its events"""

    finished = "finished"
    """The run ended with RUN_FINISHED"""

    cancelled = "cancelled"
    """The run was cancelled and ended with RUN_FINISHED's cancelled outcome"""

    error = "error"
    """The run ended with RUN_ERROR"""


class ThreadKind(StrEnum):
    general = "general"
    """The user's one lifelong chat with the agent"""

    subject = "subject"
    """The user's one chat with the agent about a wiki subject"""

    deep_research = "deep_research"
    """One deep research run, a new thread each time"""

    source_refresh = "source_refresh"
    """The user's one thread of runs that refresh the sources their notes cite"""


class RunErrorCode(StrEnum):
    recursion_limit = "recursion_limit"
    """The run took more graph steps than its recursion limit"""

    model_error = "model_error"
    """The model, or the graph around it, failed"""

    tool_error = "tool_error"
    """A tool raised, or opening the graph and what the run holds open failed"""

    timeout = "timeout"
    """A call the run made timed out"""

    storage_error = "storage_error"
    """Recording one of the run's events in Postgres failed"""


class RunChannel(StrEnum):
    events = "run_events"
    """Notified with a run's id when the run records an event"""

    cancels = "run_cancels"
    """Notified with a run's id when someone asks to cancel the run"""


class MessageRole(StrEnum):
    user = "user"
    """The user's text"""

    assistant = "assistant"
    """The agent's final answer"""


class SourceKind(StrEnum):
    page = "page"
    """A web page, its text read by trafilatura"""

    pdf = "pdf"
    """A PDF, read by Docling in the run's sandbox"""

    transcript = "transcript"
    """A video's captions, one line each with its time"""

    code = "code"
    """A code or plain text file, one line each"""

    snippet = "snippet"
    """A search result's text, which counts as read but partial and has no snapshot"""


class SourceCheckStatus(StrEnum):
    unchanged = "unchanged"
    """The last check found the cited text as it was; the next waits twice as long"""

    changed = "changed"
    """The source's text changed; a refresh run is due"""

    unreadable = "unreadable"
    """The last check couldn't read the source; the next waits as long as the last"""

    refreshed = "refreshed"
    """A refresh run moved the wiki to a newer snapshot, which is checked instead, and
    no page cites this one any more"""

    outdated = "outdated"
    """Only pages with lines the user wrote still cite it after a refresh run to
    changed_to; the next check looks for a change from changed_to"""
