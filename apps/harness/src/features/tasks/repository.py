from collections.abc import Sequence
from typing import Any
from uuid import UUID

from ag_ui.core import InputContent
from pydantic import TypeAdapter
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.runs.models import Run
from src.features.threads.enums import MessageRole, ThreadKind
from src.features.threads.models import Message, Thread

_CONTENT: TypeAdapter[str | list[InputContent]] = TypeAdapter(str | list[InputContent])
"""A user message's content as the transcript keeps it"""


async def list_task_threads(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    ids: Sequence[UUID] | None,
    limit: int,
    offset: int,
) -> Sequence[Row[Any]]:
    """A page of the user's task threads, newest first, only those in ids when given:
    each one's id, parent_thread_id, created_at and updated_at"""
    query = (
        select(Thread.id, Thread.parent_thread_id, Thread.created_at, Thread.updated_at)
        .where(
            Thread.user_id == user_id,
            Thread.kind == ThreadKind.research,
            Thread.parent_thread_id.is_not(None),
        )
        .order_by(Thread.created_at.desc(), Thread.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if ids is not None:
        query = query.where(Thread.id.in_(ids))
    async with sessions() as session:
        return (await session.execute(query)).all()


async def list_user_contents(
    sessions: async_sessionmaker[AsyncSession], thread_id: UUID
) -> list[str | list[InputContent]]:
    """The content of each message the user typed on the thread, oldest first"""
    async with sessions() as session:
        contents = await session.scalars(
            select(Message.content)
            .join(Run, Run.id == Message.run_id)
            .where(
                Message.thread_id == thread_id,
                Message.role == MessageRole.user,
                Run.scheduled.is_(False),
            )
            .order_by(Message.created_at)
        )
        return [_CONTENT.validate_python(content) for content in contents]
