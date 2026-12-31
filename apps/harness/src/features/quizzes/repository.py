from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.actor import current_actor
from src.features.quizzes import models
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizRead,
    QuizResponseWrite,
    QuizWrite,
    TopicCardRead,
    TopicCardWrite,
)
from src.features.runs.models import Run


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


async def _quizzes(session: AsyncSession, found: Select) -> list[QuizRead]:
    """The quizzes found selects, in its order, with their questions, options,
    citations and responses"""
    rows = (await session.scalars(found)).all()
    parts = {
        model: (
            await session.scalars(
                select(model)
                .where(model.quiz_id.in_([row.id for row in rows]))
                .order_by(*model.__table__.primary_key)
            )
        ).all()
        for model in (
            models.QuizQuestion,
            models.QuizOption,
            models.QuizCitation,
            models.QuizResponse,
        )
    }
    return [
        QuizRead(
            id=row.id,
            user_id=row.user_id,
            run_id=row.run_id,
            topic=row.topic,
            type=row.type,
            questions=tuple(
                QuizQuestionWrite(
                    format=question.format,
                    question=question.question,
                    reference_answer=question.reference_answer,
                    options=tuple(
                        QuizOptionWrite(text=option.text, correct=option.correct)
                        for option in parts[models.QuizOption]
                        if (option.quiz_id, option.question_number)
                        == (row.id, question.question_number)
                    ),
                    citations=tuple(
                        QuizCitationWrite(
                            source_id=citation.source_id,
                            version=citation.version,
                            line_start=citation.line_start,
                            line_end=citation.line_end,
                        )
                        for citation in parts[models.QuizCitation]
                        if (citation.quiz_id, citation.question_number)
                        == (row.id, question.question_number)
                    ),
                )
                for question in parts[models.QuizQuestion]
                if question.quiz_id == row.id
            ),
            responses=tuple(
                QuizResponseWrite(
                    question_number=response.question_number,
                    option_number=response.option_number,
                    text=response.text,
                    correct=response.correct,
                    reason=response.reason,
                )
                for response in parts[models.QuizResponse]
                if response.quiz_id == row.id
            ),
        )
        for row in rows
    ]


async def get_quiz(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, quiz_id: UUID
) -> QuizRead | None:
    """The user's quiz quiz_id"""
    async with sessions() as session:
        found = await _quizzes(
            session,
            select(models.Quiz).where(
                models.Quiz.id == quiz_id, models.Quiz.user_id == user_id
            ),
        )
    return found[0] if found else None


async def list_quizzes(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, thread_id: UUID
) -> list[QuizRead]:
    """The user's quizzes that the thread's runs wrote, oldest first"""
    async with sessions() as session:
        return await _quizzes(
            session,
            select(models.Quiz)
            .join(Run, Run.id == models.Quiz.run_id)
            .where(Run.thread_id == thread_id, models.Quiz.user_id == user_id)
            .order_by(models.Quiz.created_at),
        )


@asynccontextmanager
async def quiz_responses_kept(
    sessions: async_sessionmaker[AsyncSession],
    quiz_id: UUID,
    responses: Sequence[QuizResponseWrite],
) -> AsyncIterator[dict[int, bool]]:
    """Locks quiz_id and gives whether each answer it has is right, by question number;
    keeps responses on leaving, unless the body raises"""
    async with sessions.begin() as session:
        await session.execute(
            select(models.Quiz.id).where(models.Quiz.id == quiz_id).with_for_update()
        )
        rows = await session.execute(
            select(
                models.QuizResponse.question_number, models.QuizResponse.correct
            ).where(models.QuizResponse.quiz_id == quiz_id)
        )
        yield {row.question_number: row.correct for row in rows}
        await session.execute(
            insert(models.QuizResponse),
            [{"quiz_id": quiz_id, **response.model_dump()} for response in responses],
        )


async def list_topic_cards(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    topics: Sequence[str] | None,
    limit: int,
) -> list[TopicCardRead]:
    """The user's cards on topics, or on any of their topics for none, at most limit"""
    found = select(models.TopicExpertise).where(
        models.TopicExpertise.user_id == user_id
    )
    if topics is not None:
        found = found.where(models.TopicExpertise.topic.in_(topics))
    async with sessions() as session:
        rows = await session.scalars(
            found.order_by(models.TopicExpertise.topic).limit(limit)
        )
        return [TopicCardRead.model_validate(row, from_attributes=True) for row in rows]


async def review_topic_card(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    topic: str,
    review: Callable[[TopicCardWrite | None], TopicCardWrite],
) -> None:
    """Saves review of the user's card on topic, of none when they have no card on it,
    holding the card's row while it reviews"""
    async with sessions.begin() as session:
        row = await session.scalar(
            select(models.TopicExpertise)
            .where(
                models.TopicExpertise.user_id == user_id,
                models.TopicExpertise.topic == topic,
            )
            .with_for_update()
        )
        card = review(
            None
            if row is None
            else TopicCardWrite.model_validate(row, from_attributes=True)
        ).model_dump()
        await session.execute(
            insert(models.TopicExpertise)
            .values(user_id=user_id, topic=topic, **card)
            .on_conflict_do_update(
                index_elements=[
                    models.TopicExpertise.user_id,
                    models.TopicExpertise.topic,
                ],
                set_={
                    **card,
                    "updated_at": func.now(),
                    "updated_by": current_actor(),
                },
            )
        )
