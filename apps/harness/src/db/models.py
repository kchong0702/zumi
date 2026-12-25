from datetime import datetime, timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db.base import Base, EnumText
from src.db.enums import (
    Comparison,
    ExperimentAuthor,
    JobKind,
    MessageRole,
    QuestionFormat,
    QuizType,
    RunErrorCode,
    RunStatus,
    SourceFinder,
    SourceKind,
    Subject,
    ThreadKind,
    Verdict,
)


class Thread(Base):
    """One conversation of a user, whose kind decides the agent it is with: their
    general chat, a wiki folder's note chat, one deep research job, naming the thread
    that started it, or their source refresh runs"""

    __tablename__ = "threads"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'note') = (subject IS NOT NULL)", name="ck_threads_subject"
        ),
        Index(
            "ix_threads_user_id_kind_subject",
            "user_id",
            "kind",
            "subject",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("kind <> 'research'"),
        ),
        Index("ix_threads_user_id_kind", "user_id", "kind"),
    )

    id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[UUID]
    kind: Mapped[ThreadKind] = mapped_column(EnumText(ThreadKind))
    subject: Mapped[str | None]
    parent_thread_id: Mapped[UUID | None] = mapped_column(ForeignKey("threads.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Run(Base):
    """Each run of an agent on a thread, with the turn it ran"""

    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("id", "thread_id", name="uq_runs_id_thread_id"),
        Index(
            "ix_runs_running_thread_id",
            "thread_id",
            unique=True,
            postgresql_where=text("status IN ('registering', 'pending', 'running')"),
        ),
        Index(
            "ix_runs_registering_created_at",
            "created_at",
            postgresql_where=text("status = 'registering'"),
        ),
        Index(
            "ix_runs_pending_created_at",
            "created_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_runs_thread_id_created_at", "thread_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID] = mapped_column(ForeignKey("threads.id"))
    client_id: Mapped[str]
    status: Mapped[RunStatus] = mapped_column(EnumText(RunStatus))
    error_code: Mapped[RunErrorCode | None] = mapped_column(EnumText(RunErrorCode))
    error: Mapped[str | None]
    input: Mapped[dict[str, JsonValue]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    first_token_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    cancel_requested_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    started_at: Mapped[datetime | None]


class RunOwner(Base):
    """The process running each running run, while it runs it, and when it last marked
    the run alive"""

    __tablename__ = "run_owners"
    __table_args__ = (Index("ix_run_owners_heartbeat_at", "heartbeat_at"),)

    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    owner: Mapped[str]
    heartbeat_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RunEvent(Base):
    """Every AG-UI event a run sent, in order"""

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_id_id", "run_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    agent: Mapped[str]
    type: Mapped[str] = mapped_column(Computed("event->>'type'", persisted=True))
    event: Mapped[dict[str, JsonValue]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Message(Base):
    """The transcript: each run's user text and the agent's final answer"""

    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "thread_id"],
            ["runs.id", "runs.thread_id"],
            ondelete="CASCADE",
            name="fk_messages_run_id_thread_id_runs",
        ),
        Index("ix_messages_thread_id_created_at", "thread_id", "created_at"),
        Index("ix_messages_run_id", "run_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID]
    run_id: Mapped[str]
    role: Mapped[MessageRole] = mapped_column(EnumText(MessageRole))
    content: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OutboxMessage(Base):
    """Each NATS message a committed change announces, written in the change's
    transaction and deleted once JetStream acknowledges it"""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subject: Mapped[Subject] = mapped_column(EnumText(Subject))
    message: Mapped[dict[str, JsonValue]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RunModelUsage(Base):
    """Tokens each agent of a run spent on each model"""

    __tablename__ = "run_model_usage"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "agent", "provider", "model", postgresql_nulls_not_distinct=True
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    agent: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str | None]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    reasoning_tokens: Mapped[int]
    cached_input_tokens: Mapped[int]
    cache_write_input_tokens: Mapped[int]


class RunToolUsage(Base):
    """How often each agent of a run called each tool, how often it failed and how long
    it took"""

    __tablename__ = "run_tool_usage"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "agent", "tool", "provider", postgresql_nulls_not_distinct=True
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    agent: Mapped[str]
    tool: Mapped[str]
    provider: Mapped[str | None]
    calls: Mapped[int]
    failures: Mapped[int]
    duration_ms: Mapped[int]


class ResearchSnapshot(Base):
    """Each distinct content a run read, stored once: a source's text, a search result's
    text or a saved image, by the id citations name"""

    __tablename__ = "research_snapshots"

    id: Mapped[str] = mapped_column(primary_key=True)
    hash: Mapped[str]
    kind: Mapped[SourceKind] = mapped_column(EnumText(SourceKind))
    title: Mapped[str | None]
    author: Mapped[str | None]
    licence: Mapped[str | None]
    doi: Mapped[str | None]
    text: Mapped[str | None]
    page_notes: Mapped[list[dict[str, JsonValue]]] = mapped_column(
        server_default=text("'[]'::jsonb")
    )
    ocr_lines: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default="{}")
    file_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchSource(Base):
    """Each address a run read, shared by all users: a link without its fragment and
    tracking parameters, or asset: and an upload's SHA-256, with the address as first
    given, without its user and tracking parameters, to download again"""

    __tablename__ = "research_sources"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    normalized_address: Mapped[str] = mapped_column(unique=True)
    address: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchSourceVersion(Base):
    """What a source gave at one time, numbered from 1"""

    __tablename__ = "research_source_versions"
    __table_args__ = (Index("ix_research_source_versions_snapshot_id", "snapshot_id"),)

    source_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_sources.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("research_snapshots.id"))
    fetched_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchRead(Base):
    """Each version of a source a run read, and whether the run cited it"""

    __tablename__ = "research_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_id", "version"],
            [
                "research_source_versions.source_id",
                "research_source_versions.version",
            ],
        ),
        UniqueConstraint("run_id", "source_id", "version"),
        Index("ix_research_reads_source_id_version", "source_id", "version"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    source_id: Mapped[UUID]
    version: Mapped[int]
    found_by: Mapped[SourceFinder] = mapped_column(EnumText(SourceFinder))
    cited: Mapped[bool] = mapped_column(server_default=text("false"))
    read_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Quiz(Base):
    """Each quiz a run wrote for a user, on the topic its result goes to"""

    __tablename__ = "quizzes"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    topic: Mapped[str]
    type: Mapped[QuizType] = mapped_column(EnumText(QuizType))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class QuizQuestion(Base):
    """Each question of a quiz, numbered from 1"""

    __tablename__ = "quiz_questions"
    __table_args__ = (
        CheckConstraint(
            "(format = 'free_text') = (reference_answer IS NOT NULL)",
            name="ck_quiz_questions_reference_answer",
        ),
    )

    quiz_id: Mapped[UUID] = mapped_column(
        ForeignKey("quizzes.id", ondelete="CASCADE"), primary_key=True
    )
    question_number: Mapped[int] = mapped_column(primary_key=True)
    format: Mapped[QuestionFormat] = mapped_column(EnumText(QuestionFormat))
    question: Mapped[str]
    reference_answer: Mapped[str | None]


class QuizOption(Base):
    """Each option of a multiple-choice question, numbered from 1, exactly one correct"""

    __tablename__ = "quiz_options"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        Index(
            "ix_quiz_options_correct",
            "quiz_id",
            "question_number",
            unique=True,
            postgresql_where=text("correct"),
        ),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    option_number: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    correct: Mapped[bool]


class QuizCitation(Base):
    """The lines of a source's version that answer each question"""

    __tablename__ = "quiz_citations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_id", "version"],
            [
                "research_source_versions.source_id",
                "research_source_versions.version",
            ],
        ),
        CheckConstraint("line_end >= line_start", name="ck_quiz_citations_lines"),
        Index("ix_quiz_citations_source_id_version", "source_id", "version"),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    line_start: Mapped[int] = mapped_column(primary_key=True)
    line_end: Mapped[int]


class QuizResponse(Base):
    """The user's answer to each question, as marked, once per question"""

    __tablename__ = "quiz_responses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["quiz_id", "question_number", "option_number"],
            [
                "quiz_options.quiz_id",
                "quiz_options.question_number",
                "quiz_options.option_number",
            ],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "num_nonnulls(option_number, text) = 1", name="ck_quiz_responses_answer"
        ),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    option_number: Mapped[int | None]
    text: Mapped[str | None]
    correct: Mapped[bool]
    reason: Mapped[str]
    answered_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Experiment(Base):
    """Each experiment declared before it runs: its hypothesis, prediction, metric and
    the code its runs execute, a new row whenever the code changes"""

    __tablename__ = "experiments"
    __table_args__ = (Index("ix_experiments_user_id_name", "user_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID]
    name: Mapped[str]
    hypothesis: Mapped[str]
    metric_name: Mapped[str]
    operator: Mapped[Comparison] = mapped_column(EnumText(Comparison))
    threshold: Mapped[float]
    script_path: Mapped[str]
    files: Mapped[dict[str, str]] = mapped_column(JSONB)
    code_sha256: Mapped[str]
    created_by: Mapped[ExperimentAuthor] = mapped_column(EnumText(ExperimentAuthor))
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ExperimentRun(Base):
    """The log of every experiment run: what its code printed, the metrics it wrote and
    its verdict"""

    __tablename__ = "experiment_runs"
    __table_args__ = (Index("ix_experiment_runs_experiment_id", "experiment_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    experiment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("experiments.id", ondelete="CASCADE")
    )
    started_by: Mapped[ExperimentAuthor] = mapped_column(EnumText(ExperimentAuthor))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]
    exit_code: Mapped[int]
    output: Mapped[str]
    metrics: Mapped[dict[str, float]] = mapped_column(JSONB)
    verdict: Mapped[Verdict] = mapped_column(EnumText(Verdict))
    error: Mapped[str | None]

    experiment: Mapped[Experiment] = relationship()
    """The experiment whose code ran"""


class ExperimentNote(Base):
    """The note each experiment the user added to one is in, and the run it shows"""

    __tablename__ = "experiment_notes"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    note_path: Mapped[str]
    experiment_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("experiment_runs.id", ondelete="CASCADE")
    )
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScheduledJob(Base):
    """The harness's own repeating jobs, one row per kind and what it is about, each
    with when it runs next, the gap after each run and its own facts"""

    __tablename__ = "scheduled_jobs"
    __table_args__ = (Index("ix_scheduled_jobs_next_run_at", "next_run_at"),)

    kind: Mapped[JobKind] = mapped_column(EnumText(JobKind), primary_key=True)
    subject: Mapped[str] = mapped_column(primary_key=True)
    next_run_at: Mapped[datetime]
    every: Mapped[timedelta]
    last_run_at: Mapped[datetime | None]
    state: Mapped[dict[str, JsonValue]] = mapped_column(
        server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
