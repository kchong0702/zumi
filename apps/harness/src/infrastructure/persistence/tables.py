from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

metadata = MetaData()
"""The harness's own tables, which its Alembic migrations create"""

threads = Table(
    "threads",
    metadata,
    Column("id", Uuid, primary_key=True, server_default=func.gen_random_uuid()),
    Column("user_id", Uuid, nullable=False),
    Column("kind", Text, nullable=False),
    Column("subject", Text),
    Column("parent_thread_id", Uuid, ForeignKey("threads.id")),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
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
"""One conversation of a user, whose kind decides the agent it is with: their general
chat, a wiki folder's note chat, one deep research job, naming the thread that
started it, or their source refresh runs"""

runs = Table(
    "runs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("thread_id", Uuid, ForeignKey("threads.id"), nullable=False),
    Column("client_id", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("error_code", Text),
    Column("error", Text),
    Column("input", JSONB, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Column("first_token_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Column("cancel_requested_at", DateTime(timezone=True)),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("started_at", DateTime(timezone=True)),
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
"""Each run of an agent on a thread, with the turn it ran"""

run_owners = Table(
    "run_owners",
    metadata,
    Column("run_id", Text, ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True),
    Column("owner", Text, nullable=False),
    Column(
        "heartbeat_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
    Index("ix_run_owners_heartbeat_at", "heartbeat_at"),
)
"""The process running each running run, while it runs it, and when it last marked
the run alive"""

run_events = Table(
    "run_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False),
    Column("agent", Text, nullable=False),
    Column("type", Text, Computed("event->>'type'", persisted=True), nullable=False),
    Column("event", JSONB, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Index("ix_run_events_run_id_id", "run_id", "id"),
)
"""Every AG-UI event a run sent, in order"""

messages = Table(
    "messages",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("thread_id", Uuid, nullable=False),
    Column("run_id", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    ForeignKeyConstraint(
        ["run_id", "thread_id"],
        ["runs.id", "runs.thread_id"],
        ondelete="CASCADE",
        name="fk_messages_run_id_thread_id_runs",
    ),
    Index("ix_messages_thread_id_created_at", "thread_id", "created_at"),
    Index("ix_messages_run_id", "run_id"),
)
"""The transcript: each run's user text and the agent's final answer"""

task_notifications = Table(
    "task_notifications",
    metadata,
    Column("run_id", Text, nullable=False),
    Column("claimed_by", Text),
    Column("wake_attempts", Integer, nullable=False, server_default=text("0")),
    PrimaryKeyConstraint("run_id", name="pk_task_notifications"),
    ForeignKeyConstraint(
        ["run_id"],
        ["runs.id"],
        ondelete="CASCADE",
        name="fk_task_notifications_run_id_runs",
    ),
    ForeignKeyConstraint(
        ["claimed_by"],
        ["runs.id"],
        ondelete="SET NULL",
        name="fk_task_notifications_claimed_by_runs",
    ),
)
"""Each ended run of a thread another thread started, until that parent thread's
agent hears how the run ended or the wake run that claimed it, claimed_by, finishes,
with how many wake runs failed with it, wake_attempts"""

run_model_usage = Table(
    "run_model_usage",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False),
    Column("agent", Text, nullable=False),
    Column("provider", Text, nullable=False),
    Column("model", Text),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("reasoning_tokens", Integer, nullable=False),
    Column("cached_input_tokens", Integer, nullable=False),
    Column("cache_write_input_tokens", Integer, nullable=False),
    UniqueConstraint(
        "run_id", "agent", "provider", "model", postgresql_nulls_not_distinct=True
    ),
)
"""Tokens each agent of a run spent on each model"""

run_tool_usage = Table(
    "run_tool_usage",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="CASCADE"), nullable=False),
    Column("agent", Text, nullable=False),
    Column("tool", Text, nullable=False),
    Column("provider", Text),
    Column("calls", Integer, nullable=False),
    Column("failures", Integer, nullable=False),
    Column("duration_ms", Integer, nullable=False),
    UniqueConstraint(
        "run_id", "agent", "tool", "provider", postgresql_nulls_not_distinct=True
    ),
)
"""How often each agent of a run called each tool, how often it failed and how
long it took"""

research_snapshots = Table(
    "research_snapshots",
    metadata,
    Column("id", Text, primary_key=True),
    Column("hash", Text, nullable=False, unique=True),
    Column("kind", Text, nullable=False),
    Column("title", Text),
    Column("author", Text),
    Column("licence", Text),
    Column("doi", Text),
    Column("text", Text),
    Column("page_notes", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("ocr_lines", ARRAY(Integer), nullable=False, server_default="{}"),
    Column("file_id", Text),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
"""Each distinct content a run read, stored once: a source's text, a search result's
text or a saved image, by the id citations name"""

research_sources = Table(
    "research_sources",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("normalized_address", Text, nullable=False, unique=True),
    Column("address", Text, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
"""Each address a run read, shared by all users: a link without its fragment and
tracking parameters, or asset: and an upload's SHA-256, with the address as first
given, without its user and tracking parameters, to download again"""

research_source_versions = Table(
    "research_source_versions",
    metadata,
    Column(
        "source_id",
        Uuid,
        ForeignKey("research_sources.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("version", Integer, primary_key=True),
    Column("snapshot_id", Text, ForeignKey("research_snapshots.id"), nullable=False),
    Column(
        "fetched_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Index("ix_research_source_versions_snapshot_id", "snapshot_id"),
)
"""What a source gave at one time, numbered from 1"""

research_reads = Table(
    "research_reads",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="SET NULL")),
    Column("source_id", Uuid, nullable=False),
    Column("version", Integer, nullable=False),
    Column("found_by", Text, nullable=False),
    Column("cited", Boolean, nullable=False, server_default=text("false")),
    Column(
        "read_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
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
"""Each version of a source a run read, and whether the run cited it"""

quizzes = Table(
    "quizzes",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="SET NULL")),
    Column("topic", Text, nullable=False),
    Column("type", Text, nullable=False),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
"""Each quiz a run wrote for a user, on the topic its result goes to"""

quiz_questions = Table(
    "quiz_questions",
    metadata,
    Column(
        "quiz_id",
        Uuid,
        ForeignKey("quizzes.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("question_number", Integer, primary_key=True),
    Column("format", Text, nullable=False),
    Column("question", Text, nullable=False),
    Column("reference_answer", Text),
    CheckConstraint(
        "(format = 'free_text') = (reference_answer IS NOT NULL)",
        name="ck_quiz_questions_reference_answer",
    ),
)
"""Each question of a quiz, numbered from 1"""

quiz_options = Table(
    "quiz_options",
    metadata,
    Column("quiz_id", Uuid, primary_key=True),
    Column("question_number", Integer, primary_key=True),
    Column("option_number", Integer, primary_key=True),
    Column("text", Text, nullable=False),
    Column("correct", Boolean, nullable=False),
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
"""Each option of a multiple-choice question, numbered from 1, exactly one correct"""

quiz_citations = Table(
    "quiz_citations",
    metadata,
    Column("quiz_id", Uuid, primary_key=True),
    Column("question_number", Integer, primary_key=True),
    Column("source_id", Uuid, primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("line_start", Integer, primary_key=True),
    Column("line_end", Integer, nullable=False),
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
"""The lines of a source's version that answer each question"""

quiz_responses = Table(
    "quiz_responses",
    metadata,
    Column("quiz_id", Uuid, primary_key=True),
    Column("question_number", Integer, primary_key=True),
    Column("option_number", Integer),
    Column("text", Text),
    Column("correct", Boolean, nullable=False),
    Column("reason", Text, nullable=False),
    Column(
        "answered_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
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
"""The user's answer to each question, as marked, once per question"""

experiments = Table(
    "experiments",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("name", Text, nullable=False),
    Column("hypothesis", Text, nullable=False),
    Column("metric_name", Text, nullable=False),
    Column("operator", Text, nullable=False),
    Column("threshold", Double, nullable=False),
    Column("script_path", Text, nullable=False),
    Column("files", JSONB, nullable=False),
    Column("code_sha256", Text, nullable=False),
    Column("created_by", Text, nullable=False),
    Column("run_id", Text, ForeignKey("runs.id", ondelete="SET NULL")),
    Column(
        "created_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
    Index("ix_experiments_user_id_name", "user_id", "name"),
)
"""Each experiment declared before it runs: its hypothesis, prediction, metric and
the code its runs execute, a new row whenever the code changes"""

experiment_runs = Table(
    "experiment_runs",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column(
        "experiment_id",
        BigInteger,
        ForeignKey("experiments.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("started_by", Text, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=False),
    Column("exit_code", Integer, nullable=False),
    Column("output", Text, nullable=False),
    Column("metrics", JSONB, nullable=False),
    Column("verdict", Text, nullable=False),
    Column("error", Text),
    Index("ix_experiment_runs_experiment_id", "experiment_id"),
)
"""The log of every experiment run: what its code printed, the metrics it wrote and
its verdict"""

experiment_notes = Table(
    "experiment_notes",
    metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("name", Text, primary_key=True),
    Column("note_path", Text, nullable=False),
    Column(
        "experiment_run_id",
        BigInteger,
        ForeignKey("experiment_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "added_at", DateTime(timezone=True), nullable=False, server_default=func.now()
    ),
)
"""The note each experiment the user added to one is in, and the run it shows"""

source_checks = Table(
    "source_checks",
    metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("source_id", Text, primary_key=True),
    Column("status", Text, nullable=False),
    Column("interval_days", Integer, nullable=False),
    Column("checked_at", DateTime(timezone=True), nullable=False),
    Column("next_check_at", DateTime(timezone=True), nullable=False),
    Column("changed_to", Text),
    Index("ix_source_checks_next_check_at", "next_check_at"),
)
"""When each snapshot a user's notes cite was last checked against its source, what
the check found and when the next is due"""
