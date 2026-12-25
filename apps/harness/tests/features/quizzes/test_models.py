from uuid import uuid4

import pytest
from sqlalchemy import Engine, insert
from sqlalchemy.exc import IntegrityError

from src.features.quizzes.models import Quiz, QuizOption, QuizQuestion
from tests.conftest import DATABASE_URL

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


@pytest.mark.parametrize(
    ("question", "option", "constraint"),
    [
        (0, 1, "ck_quiz_questions_question_number"),
        (1, 0, "ck_quiz_options_option_number"),
    ],
)
def test_questions_and_options_are_numbered_from_one(
    database: Engine, question: int, option: int, constraint: str
):
    quiz = uuid4()

    with pytest.raises(IntegrityError, match=constraint), database.begin() as session:
        session.execute(
            insert(Quiz).values(id=quiz, user_id=uuid4(), topic="Pods", type="quick")
        )
        session.execute(
            insert(QuizQuestion).values(
                quiz_id=quiz,
                question_number=question,
                format="multiple_choice",
                question="What runs?",
            )
        )
        session.execute(
            insert(QuizOption).values(
                quiz_id=quiz,
                question_number=question,
                option_number=option,
                text="A pod",
                correct=True,
            )
        )
