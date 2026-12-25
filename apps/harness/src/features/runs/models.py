from datetime import datetime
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
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.features.runs.enums import (
    MessageRole,
    RunErrorCode,
    RunStatus,
    Subject,
    ThreadKind,
)


class Thread(AuditMixin, Base):
    """One conversation of a user, whose kind decides the agent it is with: their
    general chat, a wiki folder's note chat, one deep research job, naming the thread
    that started it, or their runs of one background work"""

    __tablename__ = "threads"
    __table_args__ = (
        CheckConstraint(
            "(kind IN ('note', 'background')) = (subject IS NOT NULL)", name="subject"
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


class Run(AuditMixin, Base):
    """Each run of an agent on a thread, with the turn it ran"""

    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("id", "thread_id"),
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
    first_token_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    cancel_requested_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    started_at: Mapped[datetime | None]


class RunOwner(AuditMixin, Base):
    """The process running each running run, while it runs it, and when it last marked
    the run alive"""

    __tablename__ = "run_owners"
    __table_args__ = (Index("ix_run_owners_heartbeat_at", "heartbeat_at"),)

    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    owner: Mapped[str]
    heartbeat_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RunEvent(AuditMixin, Base):
    """Every AG-UI event a run sent, in order"""

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_id_id", "run_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    agent: Mapped[str]
    type: Mapped[str] = mapped_column(Computed("event->>'type'", persisted=True))
    event: Mapped[dict[str, JsonValue]]


class Message(AuditMixin, Base):
    """The transcript: each run's user text and the agent's final answer"""

    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "thread_id"],
            ["runs.id", "runs.thread_id"],
            ondelete="CASCADE",
        ),
        Index("ix_messages_thread_id_created_at", "thread_id", "created_at"),
        Index("ix_messages_run_id", "run_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID]
    run_id: Mapped[str]
    role: Mapped[MessageRole] = mapped_column(EnumText(MessageRole))
    content: Mapped[str]


class OutboxMessage(AuditMixin, Base):
    """Each message for another service a committed change announces, written in the
    change's transaction and deleted once the message queue has it"""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subject: Mapped[Subject] = mapped_column(EnumText(Subject))
    message: Mapped[dict[str, JsonValue]]


class Wake(AuditMixin, Base):
    """Each ended task run whose news the agent of the thread that started the task is
    still to be woken for, and when a process may next try"""

    __tablename__ = "wakes"
    __table_args__ = (Index("ix_wakes_next_attempt_at", "next_attempt_at"),)

    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True
    )
    thread_id: Mapped[UUID] = mapped_column(
        ForeignKey("threads.id", ondelete="CASCADE")
    )
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RunModelUsage(AuditMixin, Base):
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


class RunToolUsage(AuditMixin, Base):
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
