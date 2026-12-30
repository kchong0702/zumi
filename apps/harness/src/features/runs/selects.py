from datetime import datetime
from uuid import UUID

from ag_ui.core import EventType
from sqlalchemy import ColumnElement, exists, func, literal_column, or_, select, true

from src.features.runs.constants import (
    ACTIVE_STATUSES,
    REFUSED_DECISION_CODES,
    RUN_QUEUED,
)
from src.features.runs.models import Run, RunEvent
from src.features.threads.models import Message

COUNTS_AS_LATEST = or_(
    Run.started_at.is_not(None),
    Run.status.in_(ACTIVE_STATUSES),
    ~exists().where(
        RunEvent.run_id == Run.id,
        RunEvent.type == EventType.CUSTOM,
        RunEvent.event["name"].astext == RUN_QUEUED,
    ),
)
"""Whether a run can be its thread's latest: it was never queued, or it left the
queue and started or waits to start"""

DECISION_STANDS = or_(
    Run.error_code.is_(None), Run.error_code.not_in(REFUSED_DECISION_CODES)
)
"""Whether a run isn't one whose decision was refused, which changed nothing"""


def page_start(
    thread_id: UUID, before: datetime | None, limit: int
) -> ColumnElement[datetime]:
    """When the oldest of the thread's latest limit messages, written before before
    when given, was written; -infinity when it has fewer"""
    return func.coalesce(
        select(Message.created_at)
        .where(
            Message.thread_id == thread_id,
            true() if before is None else Message.created_at < before,
        )
        .order_by(Message.created_at.desc())
        .offset(limit - 1)
        .limit(1)
        .scalar_subquery(),
        literal_column("'-infinity'::timestamptz"),
    )
