from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.quizzes import models
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizResponseWrite,
    QuizWrite,
)


async def create_quiz(
    sessions: async_sessionmaker[AsyncSession], quiz: QuizWrite
) -> None:
    """Records quiz with its questions, options and citations"""
    async with sessions.begin() as session:
        await session.execute(
            insert(models.Quiz).values(
                id=quiz.id,
                user_id=quiz.user_id,
                run_id=quiz.run_id,
                topic=quiz.topic,
                type=quiz.type,
            )
        )
        await session.execute(
            insert(models.QuizQuestion),
            [
                {
                    "quiz_id": quiz.id,
                    "question_number": number,
                    "format": question.format,
                    "question": question.question,
                    "reference_answer": question.reference_answer,
                }
                for number, question in enumerate(quiz.questions, 1)
            ],
        )
        options = [
            {
                "quiz_id": quiz.id,
                "question_number": number,
                "option_number": option_number,
                "text": option.text,
                "correct": option.correct,
            }
            for number, question in enumerate(quiz.questions, 1)
            for option_number, option in enumerate(question.options, 1)
        ]
        if options:
            await session.execute(insert(models.QuizOption), options)
        await session.execute(
            insert(models.QuizCitation).on_conflict_do_nothing(),
            [
                {"quiz_id": quiz.id, "question_number": number, **citation.model_dump()}
                for number, question in enumerate(quiz.questions, 1)
                for citation in question.citations
            ],
        )


async def get_quiz(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, quiz_id: UUID
) -> QuizWrite | None:
    """The user's quiz quiz_id with its questions, options and citations"""
    async with sessions() as session:
        found = (
            await session.scalars(
                select(models.Quiz).where(
                    models.Quiz.id == quiz_id, models.Quiz.user_id == user_id
                )
            )
        ).first()
        if found is None:
            return None
        questions = (
            await session.scalars(
                select(models.QuizQuestion)
                .where(models.QuizQuestion.quiz_id == quiz_id)
                .order_by(models.QuizQuestion.question_number)
            )
        ).all()
        options = (
            await session.scalars(
                select(models.QuizOption)
                .where(models.QuizOption.quiz_id == quiz_id)
                .order_by(models.QuizOption.option_number)
            )
        ).all()
        citations = (
            await session.scalars(
                select(models.QuizCitation)
                .where(models.QuizCitation.quiz_id == quiz_id)
                .order_by(
                    models.QuizCitation.source_id,
                    models.QuizCitation.version,
                    models.QuizCitation.line_start,
                )
            )
        ).all()
    return QuizWrite(
        id=found.id,
        user_id=found.user_id,
        run_id=found.run_id,
        topic=found.topic,
        type=found.type,
        questions=tuple(
            QuizQuestionWrite(
                format=question.format,
                question=question.question,
                reference_answer=question.reference_answer,
                options=tuple(
                    QuizOptionWrite(text=option.text, correct=option.correct)
                    for option in options
                    if option.question_number == question.question_number
                ),
                citations=tuple(
                    QuizCitationWrite(
                        source_id=citation.source_id,
                        version=citation.version,
                        line_start=citation.line_start,
                        line_end=citation.line_end,
                    )
                    for citation in citations
                    if citation.question_number == question.question_number
                ),
            )
            for question in questions
        ),
    )


async def create_quiz_responses(
    sessions: async_sessionmaker[AsyncSession],
    quiz_id: UUID,
    responses: Sequence[QuizResponseWrite],
) -> int | None:
    """Records the marked answers to quiz_id's questions and returns how many were
    right; None when they were marked before"""
    async with sessions.begin() as session:
        if not (
            await session.execute(
                insert(models.QuizResponse)
                .on_conflict_do_nothing()
                .returning(models.QuizResponse.question_number),
                [
                    {"quiz_id": quiz_id, **response.model_dump()}
                    for response in responses
                ],
            )
        ).all():
            return None
        return (
            await session.execute(
                select(func.count().filter(models.QuizResponse.correct)).where(
                    models.QuizResponse.quiz_id == quiz_id
                )
            )
        ).scalar_one()
