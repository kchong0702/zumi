from enum import StrEnum


class RunStatus(StrEnum):
    registering = "registering"
    """The run waits for the Zumi API to register it, which only the process holding
    the user's request can do"""

    pending = "pending"
    """The run waits for a process with a free worker to start it"""

    running = "running"
    """The run is recording its events"""

    finished = "finished"
    """The run ended with RUN_FINISHED"""

    cancelled = "cancelled"
    """The run was cancelled and ended with RUN_FINISHED's cancelled outcome"""

    error = "error"
    """The run ended with RUN_ERROR"""

    interrupted = "interrupted"
    """The run stopped to wait for the user's decision, ending with RUN_FINISHED's
    interrupt outcome; a run that resumes the thread carries the decision"""


UNENDED_STATUSES = (RunStatus.registering, RunStatus.pending, RunStatus.running)
"""The statuses of a run that hasn't ended"""

SOURCES_CITED = "sources_cited"
"""The name of the custom event that lists the snapshot ids a run cites, which is
recorded but never sent"""


class ThreadKind(StrEnum):
    general = "general"
    """The user's one lifelong chat with Zumi"""

    note = "note"
    """The user's one chat with the research agent about a wiki folder, its subject"""

    research = "research"
    """One deep research job of the research agent, a new thread each time"""

    background = "background"
    """The user's one hidden thread for each work done without them, its subject"""


class BackgroundWork(StrEnum):
    source_refresh = "source_refresh"
    """The research agent's runs that refresh the sources the user's notes cite"""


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

    plan_refused = "plan_refused"
    """The research agent's proposed plans kept failing their checks, so deep research
    ended with no plan"""

    invalid_resume = "invalid_resume"
    """The decision the run resumed with doesn't fit what the agent waits for, which
    still waits"""

    tools_unavailable = "tools_unavailable"
    """The Zumi API didn't register the run, so it could reach none of the user's
    tools"""


class RunSignal(StrEnum):
    cancel = "run_cancels"
    """Someone asked to cancel the run, so the process working on it stops"""

    pending = "run_pending"
    """The run waits for a free worker, so a process that has one starts it"""

    wake = "run_wakes"
    """The task run ended, so a process wakes the agent of the thread that started the
    task"""


class Subject(StrEnum):
    runs_started = "runs.started"
    """A run the harness started itself started, so its events can be streamed"""

    refreshes = "refreshes"
    """A cited source has a new version, so a refresh run is due for a user citing an
    older one"""


class MessageRole(StrEnum):
    user = "user"
    """The user's text"""

    assistant = "assistant"
    """The agent's final answer"""
