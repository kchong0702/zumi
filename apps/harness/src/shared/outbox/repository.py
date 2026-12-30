from collections.abc import Collection, Sequence
from datetime import datetime, timedelta

from sqlalchemy import (
    ColumnElement,
    Text,
    cast,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.shared.outbox import models
from src.shared.outbox.enums import Subject
from src.shared.outbox.schemas import OutboxMessageRead, OutboxPayload


async def create_outbox_messages(
    session: AsyncSession,
    payloads: Sequence[OutboxPayload],
    due: ColumnElement[datetime] | None = None,
) -> None:
    """Adds a message to the outbox for each payload, sent at due, else at once"""
    if payloads:
        await session.execute(
            insert(models.OutboxMessage).values(
                next_attempt_at=func.now() if due is None else due
            ),
            [
                {
                    "subject": payload.subject,
                    "message": payload.model_dump(mode="json", by_alias=True),
                }
                for payload in payloads
            ],
        )


async def lease_outbox_message(
    sessions: async_sessionmaker[AsyncSession],
    subjects: Collection[Subject],
    lease_s: float,
) -> OutboxMessageRead | None:
    """Takes the longest due message on subjects no other process holds for lease_s as
    one more attempt, none when none is due"""
    async with sessions.begin() as session:
        taken = (
            await session.execute(
                update(models.OutboxMessage)
                .where(
                    models.OutboxMessage.id
                    == select(models.OutboxMessage.id)
                    .where(
                        models.OutboxMessage.subject.in_(subjects),
                        models.OutboxMessage.next_attempt_at <= func.now(),
                    )
                    .order_by(
                        models.OutboxMessage.next_attempt_at, models.OutboxMessage.id
                    )
                    .limit(1)
                    .with_for_update(skip_locked=True)
                    .scalar_subquery()
                )
                .values(
                    attempts=models.OutboxMessage.attempts + 1,
                    next_attempt_at=func.now() + timedelta(seconds=lease_s),
                )
                .returning(
                    models.OutboxMessage.id,
                    models.OutboxMessage.subject,
                    cast(models.OutboxMessage.message, Text).label("message"),
                    models.OutboxMessage.attempts,
                    models.OutboxMessage.created_at,
                )
            )
        ).first()
    return None if taken is None else OutboxMessageRead.model_validate(taken._asdict())


async def update_outbox_message_due(
    sessions: async_sessionmaker[AsyncSession],
    message: OutboxMessageRead,
    after_s: float,
) -> None:
    """Makes the message due after_s from now, unless another process took it since"""
    async with sessions.begin() as session:
        await session.execute(
            update(models.OutboxMessage)
            .where(
                models.OutboxMessage.id == message.id,
                models.OutboxMessage.attempts == message.attempts,
            )
            .values(next_attempt_at=func.now() + timedelta(seconds=after_s))
        )


async def delete_outbox_message(
    sessions: async_sessionmaker[AsyncSession], message_id: int
) -> None:
    """Deletes the handled message"""
    async with sessions.begin() as session:
        await session.execute(
            delete(models.OutboxMessage).where(models.OutboxMessage.id == message_id)
        )
