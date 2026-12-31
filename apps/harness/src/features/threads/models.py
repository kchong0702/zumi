from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.features.threads.enums import MessageRole, ThreadKind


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


class Message(AuditMixin, Base):
    """The transcript: each run's user message as AG-UI content, as the user sent it,
    and the agent's final answer as a string"""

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
    run_id: Mapped[UUID]
    role: Mapped[MessageRole] = mapped_column(EnumText(MessageRole))
    content: Mapped[str | list[dict[str, Any]]] = mapped_column(JSONB)
