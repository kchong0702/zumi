from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.features.quizzes.enums import QuestionFormat, QuizType


class QuizOptionWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    text: str
    """The option as the user sees it"""

    correct: bool
    """Whether it is the right answer"""


class QuizCitationWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    source_id: UUID
    """The cited source"""

    version: int
    """The cited version of the source"""

    line_start: int
    """The first cited line, counted from 1"""

    line_end: int
    """The last cited line"""


class QuizQuestionWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    format: QuestionFormat
    """How the user answers it"""

    question: str
    """The question"""

    reference_answer: str | None
    """The answer a right free-text one must agree with"""

    options: tuple[QuizOptionWrite, ...]
    """A multiple-choice question's options, numbered from 1"""

    citations: tuple[QuizCitationWrite, ...]
    """The source lines that answer it"""


class QuizResponseWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question_number: int
    """The question's number, from 1"""

    option_number: int | None
    """The option picked, for a multiple-choice question"""

    text: str | None
    """The answer in the user's words, for a free-text question"""

    correct: bool
    """Whether the answer was right"""

    reason: str
    """Why, with the right answer when it was wrong"""


class QuizWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: UUID
    """The quiz's id"""

    user_id: UUID
    """The user it was written for"""

    run_id: UUID | None
    """The run that wrote it"""

    topic: str
    """The topic it tests, which its result goes to"""

    type: QuizType
    """Whether it is one question after an answer or a quiz the user asked for"""

    questions: tuple[QuizQuestionWrite, ...]
    """Its questions, numbered from 1"""


class QuizRead(QuizWrite):
    responses: tuple[QuizResponseWrite, ...]
    """The user's answers so far, as marked"""


class TopicCardWrite(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    state: int
    """FSRS's card state: 1 learning, 2 review, 3 relearning"""

    step: int | None
    """FSRS's learning or relearning step, none in review"""

    stability: float | None
    """FSRS's stability, none before the first review"""

    difficulty: float | None
    """FSRS's difficulty, none before the first review"""

    due: datetime
    """When FSRS next schedules a quiz on the topic"""

    last_review: datetime | None
    """When a quiz on the topic was last marked"""


class TopicCardRead(TopicCardWrite):
    topic: str
    """The topic's label, trimmed and lowercased"""
