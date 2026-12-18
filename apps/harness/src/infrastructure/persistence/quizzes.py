from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from src.infrastructure.persistence.tables import (
    quiz_citations,
    quiz_options,
    quiz_questions,
    quiz_responses,
    quizzes,
)
from src.infrastructure.persistence.types import (
    Quiz,
    QuizCitation,
    QuizOption,
    QuizQuestion,
    QuizResponse,
)


async def create_quiz(engine: AsyncEngine, quiz: Quiz) -> None:
    """Records quiz with its questions, options and citations"""
    async with engine.begin() as connection:
        await connection.execute(
            insert(quizzes).values(
                id=quiz.id,
                user_id=quiz.user_id,
                run_id=quiz.run_id,
                topic=quiz.topic,
                type=quiz.type,
            )
        )
        await connection.execute(
            insert(quiz_questions),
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
            await connection.execute(insert(quiz_options), options)
        await connection.execute(
            insert(quiz_citations).on_conflict_do_nothing(),
            [
                {"quiz_id": quiz.id, "question_number": number, **citation.model_dump()}
                for number, question in enumerate(quiz.questions, 1)
                for citation in question.citations
            ],
        )


async def get_quiz(engine: AsyncEngine, user_id: UUID, quiz_id: UUID) -> Quiz | None:
    """The user's quiz quiz_id with its questions, options and citations"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                select(quizzes).where(
                    quizzes.c.id == quiz_id, quizzes.c.user_id == user_id
                )
            )
        ).first()
        if found is None:
            return None
        questions = (
            await connection.execute(
                select(quiz_questions)
                .where(quiz_questions.c.quiz_id == quiz_id)
                .order_by(quiz_questions.c.question_number)
            )
        ).all()
        options = (
            await connection.execute(
                select(quiz_options)
                .where(quiz_options.c.quiz_id == quiz_id)
                .order_by(quiz_options.c.option_number)
            )
        ).all()
        citations = (
            await connection.execute(
                select(quiz_citations)
                .where(quiz_citations.c.quiz_id == quiz_id)
                .order_by(
                    quiz_citations.c.source_id,
                    quiz_citations.c.version,
                    quiz_citations.c.line_start,
                )
            )
        ).all()
    return Quiz(
        id=found.id,
        user_id=found.user_id,
        run_id=found.run_id,
        topic=found.topic,
        type=found.type,
        questions=tuple(
            QuizQuestion(
                format=question.format,
                question=question.question,
                reference_answer=question.reference_answer,
                options=tuple(
                    QuizOption(text=option.text, correct=option.correct)
                    for option in options
                    if option.question_number == question.question_number
                ),
                citations=tuple(
                    QuizCitation(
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
    engine: AsyncEngine, quiz_id: UUID, responses: Sequence[QuizResponse]
) -> int | None:
    """Records the marked answers to quiz_id's questions and returns how many were
    right; None when they were marked before"""
    async with engine.begin() as connection:
        if not (
            await connection.execute(
                insert(quiz_responses)
                .on_conflict_do_nothing()
                .returning(quiz_responses.c.question_number),
                [
                    {"quiz_id": quiz_id, **response.model_dump()}
                    for response in responses
                ],
            )
        ).all():
            return None
        return (
            await connection.execute(
                select(func.count().filter(quiz_responses.c.correct)).where(
                    quiz_responses.c.quiz_id == quiz_id
                )
            )
        ).scalar_one()
