from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    BigInteger,
    Computed,
    ForeignKey,
    Identity,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.features.runs.enums import Delivery, RunErrorCode, RunStatus


class Run(AuditMixin, Base):
    """Each run of an agent on a thread, with the turn it ran, the process that runs it
    as owner and when that process last marked it alive"""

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
        Index(
            "ix_runs_heartbeat_at",
            "heartbeat_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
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
    owner: Mapped[str | None]
    heartbeat_at: Mapped[datetime | None]
    delivery: Mapped[Delivery] = mapped_column(
        EnumText(Delivery), server_default="queue"
    )
    traceparent: Mapped[str | None]


class RunEvent(AuditMixin, Base):
    """Every AG-UI event a run sent, in order"""

    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_id_id", "run_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    agent: Mapped[str]
    type: Mapped[str] = mapped_column(Computed("event->>'type'", persisted=True))
    event: Mapped[dict[str, JsonValue]]


class RunModelUsage(AuditMixin, Base):
    """One call a run made to a model: its tokens and what it cost, kept when the run is
    deleted"""

    __tablename__ = "run_model_usage"
    __table_args__ = (
        Index("ix_run_model_usage_run_id", "run_id"),
        Index("ix_run_model_usage_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID]
    run_id: Mapped[UUID]
    agent: Mapped[str]
    provider: Mapped[str]
    model: Mapped[str | None]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    reasoning_tokens: Mapped[int]
    cached_input_tokens: Mapped[int]
    cache_write_input_tokens: Mapped[int]
    cost: Mapped[Decimal]
    currency: Mapped[str]


class RunToolUsage(AuditMixin, Base):
    """One call a run made to a tool, or to one provider the tool tried: whether it
    failed, how long it took and what it cost, kept when the run is deleted"""

    __tablename__ = "run_tool_usage"
    __table_args__ = (
        Index("ix_run_tool_usage_run_id", "run_id"),
        Index("ix_run_tool_usage_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID]
    run_id: Mapped[UUID]
    agent: Mapped[str]
    tool: Mapped[str]
    provider: Mapped[str | None]
    failed: Mapped[bool]
    duration_ms: Mapped[int]
    cost: Mapped[Decimal]
    currency: Mapped[str]
