from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from src.agents.learner.quizzes import (
    ChoiceQuestion,
    OpenQuestion,
    Option,
    Quiz,
    save_quiz,
)
from src.app.app import create_app
from src.app.container import Container
from tests.conftest import DATABASE_URL, USER, Realm

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]


def _check(quiz_id: str) -> Quiz:
    return Quiz(
        id=quiz_id,
        topic="Pods",
        check=True,
        questions=(
            ChoiceQuestion(
                kind="choice",
                question="What does a pod run?",
                options=[
                    Option(text="Containers", correct=True),
                    Option(text="VMs", correct=False),
                ],
                citations="[src_aaaaaaaaaaaa:1]",
            ),
        ),
    )


def test_a_check_answered_outside_a_run_is_marked_once_and_updates_the_topics_level(
    database: Engine, realm: Realm
):
    open_quiz = Quiz(
        id="open",
        topic="Pods",
        check=False,
        questions=(
            OpenQuestion(
                kind="open",
                question="Why pods?",
                reference_answer="They group containers.",
                citations="[src_aaaaaaaaaaaa:1]",
            ),
        ),
    )
    with TestClient(create_app(Container())) as client:
        store = client.app.state.learner_store
        for quiz in (_check("check"), open_quiz):
            client.portal.call(save_quiz, store, UUID(USER), quiz)

        answered = client.post(
            "/learner/quizzes/check/answers",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        levels = client.get("/learner/topics", headers=realm.headers())
        again = client.post(
            "/learner/quizzes/check/answers",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        missing = client.post(
            "/learner/quizzes/nope/answers",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        opened = client.post(
            "/learner/quizzes/open/answers",
            headers=realm.headers(),
            json=[{"question": 1, "text": "To group containers"}],
        )
        unanswered = client.post("/learner/quizzes/check/answers", json=[])

    assert answered.status_code == 200
    assert answered.json() == [{"question": 1, "right": True, "reason": "Right."}]
    assert [(topic["topic"], topic["level"]) for topic in levels.json()] == [
        ("Pods", "known")
    ]
    assert again.status_code == 409
    assert missing.status_code == 404
    assert opened.status_code == 422
    assert "only a run can mark" in opened.json()["detail"]
    assert unanswered.status_code in (401, 403)
