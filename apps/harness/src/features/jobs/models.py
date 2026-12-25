from datetime import datetime, timedelta

from pydantic import JsonValue
from sqlalchemy import Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.features.jobs.enums import JobKind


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
