from datetime import datetime
from typing import Literal
from uuid import UUID

from ag_ui.core import RunAgentInput, RunErrorEvent, RunFinishedEvent
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.infrastructure.persistence.enums import (
    Comparison,
    ExperimentAuthor,
    MessageRole,
    RunErrorCode,
    RunStatus,
    SourceCheckStatus,
    SourceKind,
    ThreadKind,
    Verdict,
)


class ThreadView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The thread's id, the threadId a run names"""

    kind: ThreadKind
    """What the conversation is for"""

    subject: str | None
    """The wiki folder a note thread is about, none for other kinds"""

    created_at: datetime
    """When the thread was made"""


class ModelUsage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    agent: str
    """The agent that called the model, such as sothoth or a subagent"""

    provider: str
    """The provider the agent's model family runs on: openai, anthropic or gateway"""

    model: str | None
    """The model, such as gpt-6-luna, when its chat model names it"""

    input_tokens: int
    """Every prompt token charged, cached ones included"""

    output_tokens: int
    """Every generated token, reasoning included"""

    reasoning_tokens: int
    """Output tokens spent on reasoning"""

    cached_input_tokens: int
    """Input tokens read from the provider's cache"""

    cache_write_input_tokens: int
    """Input tokens written to the provider's cache"""


class ProviderCalls(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    provider: str
    """The service that answered the tool calls, such as brave"""

    calls: int
    """How many tool calls it answered"""


class ModelTokens(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    model: str | None
    """The model, when its chat model names it"""

    input_tokens: int
    """Every prompt token charged, cached ones included"""

    output_tokens: int
    """Every generated token, reasoning included"""


class ToolUsage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    agent: str
    """The agent that called the tool"""

    tool: str
    """The tool's name, such as web_search"""

    provider: str | None
    """The service that answered, for a tool that reports one, such as site_apis"""

    calls: int
    """Times the agent called the tool"""

    failures: int
    """Calls that raised or returned an error to the model"""

    duration_ms: int
    """Time spent in all the calls, in milliseconds"""


class RunEnd(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    status: RunStatus
    """How the run ended"""

    error_code: RunErrorCode | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    event: RunFinishedEvent | RunErrorEvent
    """The terminal event the run sent"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime
    """When the run ended"""

    answer: str
    """The agent's final text, empty when it gave none"""

    model_usage: list[ModelUsage]
    """Tokens each agent spent on each model"""

    tool_usage: list[ToolUsage]
    """Each agent's calls to each tool"""


class RunView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: str
    """The run's id, the client's runId"""

    thread_id: UUID
    """The thread the run is on"""

    status: RunStatus
    """Where the run is"""

    error_code: RunErrorCode | None
    """Why the run failed, when it did"""

    error: str | None
    """The error the run failed with, for a person to read"""

    created_at: datetime
    """When the run was created"""

    first_token_at: datetime | None
    """When the run streamed its first text"""

    finished_at: datetime | None
    """When the run ended"""


class ParentThread(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The thread whose agent started the thread"""

    kind: ThreadKind
    """That thread's kind, which decides its agent"""

    user_id: UUID
    """The user both threads belong to"""


class LatestRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run"""

    status: RunStatus
    """Where it is"""

    error_code: RunErrorCode | None
    """Why it failed, when it did"""

    answer: str | None
    """The agent's final answer, when it finished with one"""

    discarded: bool
    """Whether the user discarded the run's deep research plan"""


class DeepResearchRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    thread_id: UUID
    """The deep research thread"""

    run_id: str
    """Its latest run, which waits for the user, waits to start or is running"""

    status: Literal["awaiting_approval", "registering", "pending", "running"]
    """awaiting_approval while the plan waits for the user to start, edit or discard
    it, registering while the Zumi API registers the run, pending while the run waits
    for a free worker, running while the agent plans or researches"""

    question: str
    """What the user asked last on the thread, the question or a follow-up"""

    elapsed_s: float
    """Seconds since the research of that question started"""

    steps: int | None
    """How many sub-questions its plan has, none before it is written"""

    steps_done: int | None
    """How many of them are marked answered or not found, none before the plan is
    written"""

    round: int | None
    """The round the research is in, 0 while the plan waits, none before it is
    written"""

    max_rounds: int | None
    """Most rounds it takes, none before the plan is written"""

    note: str | None
    """The wiki note the report updates or creates, none before the plan is written"""


class StaleRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run's id"""

    kind: ThreadKind
    """The kind of the run's thread, which decides its agent"""

    user_id: UUID
    """The user the run's thread belongs to"""

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    input: RunAgentInput
    """The turn the run runs"""

    started_at: datetime
    """When a process first started the run"""

    resumable: bool
    """Whether the run started recently enough to resume, by the database's clock"""

    cancel_requested: bool
    """Whether someone asked to cancel the run"""

    attempts: int
    """Times a process took the run over, this time included"""


class PendingRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run's id"""

    kind: ThreadKind
    """The kind of the run's thread, which decides its agent"""

    user_id: UUID
    """The user the run's thread belongs to"""

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    input: RunAgentInput
    """The turn the run runs"""

    started_at: datetime
    """When the claim started the run"""


class UnreadableRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The run's id"""

    kind: ThreadKind
    """The kind of the run's thread, which decides its agent"""

    started_at: datetime
    """When a process first started the run"""

    error: str
    """Why the run's stored turn could not be read"""


class EndedRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    client_id: str
    """The client that sent the run, or the harness for a run it started"""

    registering: bool
    """Whether it ended while the Zumi API was registering it"""


class ThreadMessage(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: UUID
    """The message's id"""

    run_id: str
    """The run the message belongs to"""

    role: MessageRole
    """Who wrote it"""

    content: str
    """Its text"""

    created_at: datetime
    """When it was written"""


class PageNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    start: int
    """The page's first line, counted from 1"""

    end: int
    """The page's last line"""

    note: str | None
    """What a model wrote the page covers and states, none when it couldn't"""


class SourceRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: str
    """The run that read the source"""

    scope_id: str
    """The research call that read it: the research agent's work on one message, which
    its task subagent and a run that took it over share"""

    tool_call_id: str
    """The tool call that read it"""

    kind: SourceKind
    """What the source is, which says how its text was read"""

    url: str
    """The address the agent asked for"""

    final_url: str | None
    """The address the source was read from after redirects, none for a snippet"""

    canonical_url: str
    """The address asked for, normalized, with its fragment and tracking parameters
    stripped"""

    status: int | None
    """The HTTP status the source's server answered, none when no HTTP fetch read it"""

    source_id: str | None
    """The snapshot's id, src_ and the first 12 hex digits of sha256, or an image's,
    img_ and those digits; none for a snippet"""

    sha256: str | None
    """The SHA-256 of text, or of an image's file, in hex"""

    extractor: str | None
    """The libraries and their versions that read the text"""

    title: str | None
    """The source's title, when it has one"""

    author: str | None
    """Who made an image, as its library names them, none when it names no one and
    for every other source"""

    licence: str | None
    """An image's licence, as its library names it, none when it names none and for
    every other source"""

    from_user: bool
    """Whether the user gave the source, by pasting its link or uploading it"""

    raw_url: str | None
    """The Zumi API's link to the raw file, kept by its content hash"""

    text: str | None
    """The snapshot's numbered lines joined by newlines, the first line being 1; none
    once the run ended without citing it"""

    machine_read: tuple[int, ...]
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""

    doi: str | None
    """The DOI its doi.org address or the source itself names, none when neither
    names one"""

    fetched_at: datetime
    """When the source was fetched; for a reused read, when the read it repeats was"""

    reused: bool
    """Whether the read repeats an earlier read's snapshot from the ledger instead of
    fetching the source"""

    etag: str | None = None
    """The ETag the source's server sent, none when it sent none"""

    last_modified: str | None = None
    """The Last-Modified the source's server sent, none when it sent none"""

    raw_sha256: str | None = None
    """The SHA-256 of the raw file the text was read from, in hex"""

    pages: tuple[PageNote, ...] = ()
    """The snapshot's pages, each with its note, empty when its text fits one page or
    once the text is dropped"""


class SourceCheck(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    user_id: UUID
    """The user whose notes cite the snapshot"""

    source_id: str
    """The cited snapshot"""

    status: SourceCheckStatus
    """What the last check found"""

    interval_days: int
    """How many days the last check waited for the next"""

    checked_at: datetime
    """When the source was last checked"""

    next_check_at: datetime
    """When the source is due to be checked again, or refreshed when it changed"""

    changed_to: str | None
    """The snapshot the source's text changed to, when a check read it"""


class DueSource(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    source_id: str
    """The cited snapshot"""

    url: str
    """The address its latest fetch asked for"""

    status: SourceCheckStatus | None
    """What its last check found, none before its first check"""

    due_at: datetime
    """When it was due: checked, or refreshed when its status is changed"""


class NewDeclaration(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    user_id: UUID
    """The user whose experiment it is"""

    name: str
    """The experiment's name, its folder under experiments/ in the user's wiki"""

    hypothesis: str
    """The claim the experiment tests, in plain words"""

    metric: str
    """The metric in metrics.json that decides the verdict"""

    comparison: Comparison
    """How the metric must compare with threshold for the hypothesis to hold"""

    threshold: float
    """The number the metric is compared with"""

    script: str
    """The Python file that runs the experiment and writes metrics.json"""

    files: dict[str, str]
    """The experiment's code, by path from its folder"""

    code_sha256: str
    """The SHA-256 of script and files, so a changed script is a new declaration"""

    declared_by: ExperimentAuthor
    """Who declared it: the research agent, or the user by running edited code"""

    run_id: str | None
    """The research agent's run that declared it, none for the user's"""

    scope_id: str | None
    """The research call that declared it, none for the user's"""


class Declaration(NewDeclaration):
    id: int
    """The declaration's id, which run_experiment takes"""

    created_at: datetime
    """When it was declared"""


class NewExperimentRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    declaration_id: int
    """The declaration whose code ran"""

    run_id: str | None
    """The research agent's run that ran it, none when the user ran it"""

    scope_id: str | None
    """The research call that ran it, none when the user ran it"""

    started_by: ExperimentAuthor
    """Who ran it"""

    started_at: datetime
    """When its script started"""

    finished_at: datetime
    """When its script ended"""

    exit_code: int
    """The script's exit code"""

    output: str
    """What the script printed, stdout and stderr together, its last characters when
    it printed more than the log keeps"""

    metrics: dict[str, float]
    """The numbers the script wrote to metrics.json, empty when it wrote none it could
    log"""

    verdict: Verdict
    """Whether the metric met the prediction, or the run failed"""

    error: str | None
    """Why the run failed, none unless the verdict is failed"""


class ExperimentRun(NewExperimentRun):
    id: int
    """The run's id, cited as run_<id>"""

    declaration: Declaration
    """The declaration whose code ran"""


class ExperimentNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    note: str
    """The note's path from the wiki's root"""

    experiment_run_id: int
    """The run whose result the note shows"""
