from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.features.quizzes.enums import QuestionFormat, QuizType


class Quiz(AuditMixin, Base):
    """Each quiz a run wrote for a user, on the topic its result goes to"""

    __tablename__ = "quizzes"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID]
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    topic: Mapped[str]
    type: Mapped[QuizType] = mapped_column(EnumText(QuizType))


class QuizQuestion(AuditMixin, Base):
    """Each question of a quiz, numbered from 1"""

    __tablename__ = "quiz_questions"
    __table_args__ = (
        CheckConstraint(
            "(format = 'free_text') = (reference_answer IS NOT NULL)",
            name="reference_answer",
        ),
        CheckConstraint("question_number >= 1", name="question_number"),
    )

    quiz_id: Mapped[UUID] = mapped_column(
        ForeignKey("quizzes.id", ondelete="CASCADE"), primary_key=True
    )
    question_number: Mapped[int] = mapped_column(primary_key=True)
    format: Mapped[QuestionFormat] = mapped_column(EnumText(QuestionFormat))
    question: Mapped[str]
    reference_answer: Mapped[str | None]


class QuizOption(AuditMixin, Base):
    """Each option of a multiple-choice question, numbered from 1, exactly one correct"""

    __tablename__ = "quiz_options"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        Index(
            "ix_quiz_options_correct",
            "quiz_id",
            "question_number",
            unique=True,
            postgresql_where=text("correct"),
        ),
        CheckConstraint("option_number >= 1", name="option_number"),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    option_number: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]
    correct: Mapped[bool]


class QuizCitation(AuditMixin, Base):
    """The lines of a source's version that answer each question"""

    __tablename__ = "quiz_citations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_id", "version"],
            [
                "research_source_versions.source_id",
                "research_source_versions.version",
            ],
        ),
        CheckConstraint("line_end >= line_start", name="lines"),
        Index("ix_quiz_citations_source_id_version", "source_id", "version"),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    line_start: Mapped[int] = mapped_column(primary_key=True)
    line_end: Mapped[int]


class QuizResponse(AuditMixin, Base):
    """The user's answer to each question, as marked, once per question"""

    __tablename__ = "quiz_responses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "question_number"],
            ["quiz_questions.quiz_id", "quiz_questions.question_number"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["quiz_id", "question_number", "option_number"],
            [
                "quiz_options.quiz_id",
                "quiz_options.question_number",
                "quiz_options.option_number",
            ],
            ondelete="CASCADE",
        ),
        CheckConstraint("num_nonnulls(option_number, text) = 1", name="answer"),
    )

    quiz_id: Mapped[UUID] = mapped_column(primary_key=True)
    question_number: Mapped[int] = mapped_column(primary_key=True)
    option_number: Mapped[int | None]
    text: Mapped[str | None]
    correct: Mapped[bool]
    reason: Mapped[str]
    answered_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TopicExpertise(AuditMixin, Base):
    """How well each user knows each topic, as the FSRS card of their marked quizzes
    on it"""

    __tablename__ = "topic_expertise"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    topic: Mapped[str] = mapped_column(primary_key=True)
    """The topic's label, trimmed and lowercased, as its quizzes name it"""

    state: Mapped[int]
    """FSRS's card state: 1 learning, 2 review, 3 relearning"""

    step: Mapped[int | None]
    """FSRS's learning or relearning step, none in review"""

    stability: Mapped[float | None]
    """FSRS's stability, none before the first review"""

    difficulty: Mapped[float | None]
    """FSRS's difficulty, none before the first review"""

    due: Mapped[datetime]
    """When FSRS next schedules a quiz on the topic"""

    last_review: Mapped[datetime | None]
    """When a quiz on the topic was last marked"""
