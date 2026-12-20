from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from ag_ui.core import RunAgentInput, RunErrorEvent, RunFinishedEvent
from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic.alias_generators import to_camel

from src.infrastructure.persistence.enums import (
    Comparison,
    ExperimentAuthor,
    JobKind,
    MessageRole,
    QuestionFormat,
    QuizType,
    ResearchSourceCheckStatus,
    RunErrorCode,
    RunStatus,
    SourceFinder,
    SourceKind,
    Subject,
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
    """The service that answered, for a tool that reports one, such as public_sites"""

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


class ThreadOwner(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The thread"""

    kind: ThreadKind
    """Its kind, which decides its agent"""

    user_id: UUID
    """The user it belongs to"""


class Wake(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    thread_id: UUID
    """The thread whose agent started the job, which the wake runs on"""

    run_id: str
    """The job's run that ended"""


class RunStarted(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: str
    """The run that started"""

    user_id: UUID
    """The user whose thread the run is on"""


class OutboxMessageRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The row's id, which JetStream drops a republish of"""

    subject: Subject
    """The subject the message is published on"""

    message: str
    """The message as JSON"""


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


class NewSnapshot(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    snapshot_id: str
    """The snapshot's id, src_ and the first 12 hex digits of hash, or an image's,
    img_ and those digits"""

    hash: str
    """The SHA-256 of text, or of an image's file, in hex"""

    kind: SourceKind
    """What the source is, which says how its text was read"""

    title: str | None
    """The source's title, when it has one"""

    author: str | None
    """Who made an image, as its library names them, none when it names no one and
    for every other source"""

    licence: str | None
    """An image's licence, as its library names it, none when it names none and for
    every other source"""

    doi: str | None
    """The DOI its doi.org address or the source itself names, none when neither
    names one"""

    text: str | None
    """The snapshot's lines joined by newlines, the first line being 1; none for an
    image"""

    page_notes: tuple[PageNote, ...] = ()
    """The snapshot's pages, each with its note, empty when its text fits one page"""

    ocr_lines: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""

    file_id: str | None = None
    """The original file in R2, none until the Zumi API keeps it there"""


class NewSourceRead(NewSnapshot):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: str
    """The run that read the snapshot"""

    address: str
    """The address the source was read from; a source keeps the one first given,
    without its user and tracking parameters, to download it again"""

    normalized_address: str
    """The address without its fragment and tracking parameters, or asset: and an
    upload's SHA-256"""

    found_by: SourceFinder
    """Who found the source: the user, by giving its link or file, or the agent"""

    read_at: datetime
    """When the run read it"""


class SourceRead(NewSourceRead):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    source_id: UUID
    """The source read"""

    version: int
    """The version of the source read, whose text is the snapshot's"""


class SourceVersion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    version: int
    """The version's number, from 1"""

    snapshot_id: str
    """The snapshot of what the source gave"""

    fetched_at: datetime
    """When the source gave it"""


class CheckedSource(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    address: str
    """The address the source is downloaded from"""

    snapshot_id: str
    """The snapshot of its newest text version"""


class ResearchSourceCheckState(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    status: ResearchSourceCheckStatus | None = None
    """What the last check found, none before the first"""

    snapshot_id: str | None = None
    """The snapshot the source had when it last sent etag and last_modified"""

    etag: str | None = None
    """The ETag the source last sent, which the next check asks with"""

    last_modified: str | None = None
    """The Last-Modified the source last sent, which the next check asks with"""


class ResearchRefreshRetryState(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    attempts: int
    """How many times the refresh was sent again"""


class ScheduledJob(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: JobKind
    """What the job does"""

    subject: str
    """What the job is about, such as a source's id; empty for a single job"""

    every: timedelta
    """The gap from one run of the job to the next"""

    state: dict[str, JsonValue]
    """The job's own facts, as its kind keeps them"""


class Refresh(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    user_id: UUID
    """The user whose cited reads point to an older version of the source"""

    source_id: UUID
    """The source that has a new version"""


class NewExperiment(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    user_id: UUID
    """The user whose experiment it is"""

    name: str
    """The experiment's name, its folder under experiments/ in the user's wiki"""

    hypothesis: str
    """The claim the experiment tests, in plain words"""

    metric_name: str
    """The metric in metrics.json that decides the verdict"""

    operator: Comparison
    """How the metric must compare with threshold for the hypothesis to hold"""

    threshold: float
    """The number the metric is compared with"""

    script_path: str
    """The Python file in files that runs the experiment and writes metrics.json"""

    files: dict[str, str]
    """The experiment's code, by path from its folder"""

    code_sha256: str
    """The SHA-256 of script_path and files, so changed code is a new experiment"""

    created_by: ExperimentAuthor
    """Who wrote it: the research agent, or the user by running edited code"""

    run_id: str | None
    """The research agent's run that declared it, the only run that may run it, none
    for the user's"""


class ExperimentRead(NewExperiment):
    id: int
    """The experiment's id, which run_experiment takes"""

    created_at: datetime
    """When it was created"""


class NewExperimentRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    experiment_id: int
    """The experiment whose code ran"""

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


class ExperimentRunRead(NewExperimentRun):
    id: int
    """The run's id, cited as run_<id>"""

    experiment: ExperimentRead
    """The experiment whose code ran"""


class ExperimentNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    note_path: str
    """The note's path from the wiki's root"""

    experiment_run_id: int
    """The run whose result the note shows"""


class QuizOptionWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    text: str
    """The option as the user sees it"""

    correct: bool
    """Whether it is the right answer"""


class QuizCitationWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    source_id: UUID
    """The cited source"""

    version: int
    """The cited version of the source"""

    line_start: int
    """The first cited line, counted from 1"""

    line_end: int
    """The last cited line"""


class QuizQuestionWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    format: QuestionFormat
    """How the user answers it"""

    question: str
    """The question"""

    reference_answer: str | None
    """The answer a right free-text one must agree with"""

    options: tuple[QuizOptionWrite, ...]
    """A multiple-choice question's options, numbered from 1"""

    citations: tuple[QuizCitationWrite, ...]
    """The source lines that answer it"""


class QuizWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The quiz's id"""

    user_id: UUID
    """The user it was written for"""

    run_id: str | None
    """The run that wrote it"""

    topic: str
    """The topic it tests, which its result goes to"""

    type: QuizType
    """Whether it is one question after an answer or a quiz the user asked for"""

    questions: tuple[QuizQuestionWrite, ...]
    """Its questions, numbered from 1"""


class QuizResponseWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question_number: int
    """The question's number, from 1"""

    option_number: int | None
    """The option picked, for a multiple-choice question"""

    text: str | None
    """The answer in the user's words, for a free-text question"""

    correct: bool
    """Whether the answer was right"""

    reason: str
    """Why, with the right answer when it was wrong"""
