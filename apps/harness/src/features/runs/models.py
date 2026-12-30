from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Identity,
    Index,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base
from src.db.mixins import AuditMixin


class Run(AuditMixin, Base):
    """Each run of an agent on a thread: the client that sent it, whether a due job sent
    it, when it wrote its first text and when it ended"""

    __tablename__ = "runs"
    __table_args__ = (
        UniqueConstraint("id", "thread_id"),
        Index("ix_runs_thread_id_created_at", "thread_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID] = mapped_column(ForeignKey("threads.id"))
    client_id: Mapped[str]
    scheduled: Mapped[bool] = mapped_column(server_default=false())
    first_token_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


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
