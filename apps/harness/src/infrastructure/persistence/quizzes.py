from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.tables import quiz_answers


async def create_quiz_answer(
    engine: AsyncEngine, user_id: UUID, quiz_id: str, marks: Sequence[object]
) -> bool:
    """Records the marks of user_id's answers to quiz_id; false when it has some"""
    async with engine.begin() as connection:
        return (
            await connection.execute(
                insert(quiz_answers)
                .values(user_id=user_id, quiz_id=quiz_id, marks=marks)
                .on_conflict_do_nothing()
                .returning(quiz_answers.c.quiz_id)
            )
        ).first() is not None
