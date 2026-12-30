from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, func, literal_column, select, true

from src.features.threads.models import Message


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
