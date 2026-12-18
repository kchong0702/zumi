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


class ThreadKind(StrEnum):
    general = "general"
    """The user's one lifelong chat with Zumi"""

    note = "note"
    """The user's one chat with the research agent about a wiki folder, its subject"""

    research = "research"
    """One deep research job of the research agent, a new thread each time"""

    source_refresh = "source_refresh"
    """The user's one hidden thread of the research agent's runs that refresh the
    sources their notes cite"""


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


class RunChannel(StrEnum):
    events = "run_events"
    """Notified with a run's id when the run records an event"""

    cancels = "run_cancels"
    """Notified with a run's id when someone asks to cancel the run"""

    pending = "run_pending"
    """Notified with a run's id when the run waits for a free worker"""


class Subject(StrEnum):
    wakes = "wakes"
    """A job's run ended, so the agent of the thread that started the job is woken"""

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

    image = "image"
    """An image saved into the wiki from an image library, with no text"""


class SourceFinder(StrEnum):
    user = "user"
    """The user, by pasting the source's link or uploading it"""

    agent = "agent"
    """The research agent, by searching or reading on its own"""


class QuizType(StrEnum):
    quick = "quick"
    """One multiple-choice question after an answer"""

    full = "full"
    """A quiz the user asked for"""


class QuestionFormat(StrEnum):
    multiple_choice = "multiple_choice"
    """The user picks one option, marked by code"""

    free_text = "free_text"
    """The user answers in their own words, marked by a model"""


class ExperimentAuthor(StrEnum):
    research_agent = "research_agent"
    """The research agent, through its experiment tools"""

    user = "user"
    """The user, by editing an experiment's code or running it from the editor"""


class Comparison(StrEnum):
    above = ">"
    """The metric is above the threshold"""

    at_least = ">="
    """The metric is at least the threshold"""

    below = "<"
    """The metric is below the threshold"""

    at_most = "<="
    """The metric is at most the threshold"""


class Verdict(StrEnum):
    supported = "supported"
    """The run logged the metric, and it meets the prediction"""

    refuted = "refuted"
    """The run logged the metric, and it misses the prediction"""

    failed = "failed"
    """The run exited with an error or logged no number for the metric"""


class ResearchSourceCheckStatus(StrEnum):
    unchanged = "unchanged"
    """The last check found the newest version's text; the next waits twice as long"""

    changed = "changed"
    """The last check found other text, which it added as a new version"""

    unreadable = "unreadable"
    """The last check couldn't read the source; the next waits as long as the last"""


class JobKind(StrEnum):
    check_research_source = "check_research_source"
    """Checks whether a cited source still has its newest version's text, the source's
    id being the job's subject"""

    retry_research_refresh = "retry_research_refresh"
    """Sends one user's refresh of a source again until a refresh run finishes it, the
    job's subject being the user's id and the source's, as user_id:source_id"""

    sweep_research_reads = "sweep_research_reads"
    """Deletes old uncited reads, then the sources and snapshots nothing points to"""
