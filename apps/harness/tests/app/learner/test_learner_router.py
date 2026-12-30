import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import Engine, text

from src.app.app import create_app
from src.app.container import Container
from src.features.quizzes.enums import QuestionFormat, QuizType
from src.features.quizzes.repository import create_quiz
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizWrite,
)
from tests.conftest import (
    DATABASE_URL,
    USER,
    Realm,
    RememberingStore,
    ScriptedChatModel,
)

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SOURCE = uuid4()

CITATIONS = (QuizCitationWrite(source_id=SOURCE, version=1, line_start=1, line_end=1),)


@pytest.fixture
def snapshot(database: Engine) -> None:
    """Keeps the version of the source the quizzes cite in the ledger"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text) "
                "VALUES ('src_aaaaaaaaaaaa', 'aaaa', 'page', 'Pods run containers.')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address) "
                "VALUES (:id, 'https://example.org/pods', 'https://example.org/pods')"
            ),
            {"id": SOURCE},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, "
                "snapshot_id) VALUES (:id, 1, 'src_aaaaaaaaaaaa')"
            ),
            {"id": SOURCE},
        )


CHOICE = QuizQuestionWrite(
    format=QuestionFormat.multiple_choice,
    question="What does a pod run?",
    reference_answer=None,
    options=(
        QuizOptionWrite(text="Containers", correct=True),
        QuizOptionWrite(text="VMs", correct=False),
    ),
    citations=CITATIONS,
)


OPEN = QuizQuestionWrite(
    format=QuestionFormat.free_text,
    question="Why pods?",
    reference_answer="They group containers.",
    options=(),
    citations=CITATIONS,
)


def _check(quiz_id: UUID) -> QuizWrite:
    return QuizWrite(
        id=quiz_id,
        user_id=UUID(USER),
        run_id=None,
        topic="Pods",
        type=QuizType.quick,
        questions=(CHOICE,),
    )


@pytest.mark.usefixtures("snapshot")
def test_a_check_answered_outside_a_run_is_marked_once_and_updates_the_topics_level(
    realm: Realm,
):
    check = uuid4()
    open_quiz = QuizWrite(
        id=uuid4(),
        user_id=UUID(USER),
        run_id=None,
        topic="Pods",
        type=QuizType.full,
        questions=(OPEN,),
    )
    with TestClient(create_app(Container())) as client:
        for quiz in (_check(check), open_quiz):
            client.portal.call(create_quiz, client.app.state.sessions, quiz)

        answered = client.post(
            f"/learner/quizzes/{check}/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        levels = client.get("/learner/topics", headers=realm.headers())
        again = client.post(
            f"/learner/quizzes/{check}/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        missing = client.post(
            "/learner/quizzes/nope/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        )
        opened = client.post(
            f"/learner/quizzes/{open_quiz.id}/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "text": " "}],
        )
        unanswered = client.post(
            f"/learner/quizzes/{check}/answers?dailyLimit=5", json=[]
        )

    assert answered.status_code == 200
    assert answered.json() == [{"question": 1, "right": True, "reason": "Right."}]
    assert [(topic["topic"], topic["level"]) for topic in levels.json()] == [
        ("pods", "known")
    ]
    assert again.status_code == 409
    assert missing.status_code == 404
    assert opened.status_code == 422
    assert opened.json()["detail"] == "Answer 1 must be in the user's words."
    assert unanswered.status_code in (401, 403)


@pytest.mark.usefixtures("snapshot")
def test_an_open_answer_outside_a_run_is_marked_by_the_model(realm: Realm):
    quiz = _check(uuid4()).model_copy(
        update={"type": QuizType.full, "questions": (OPEN,)}
    )
    marker = ScriptedChatModel(
        replies=[
            AIMessage(
                "",
                tool_calls=[
                    {
                        "id": "mark",
                        "name": "AnswerMark",
                        "args": {"reason": "It says why.", "right": True},
                    }
                ],
            )
        ]
    )
    with TestClient(create_app(Container())) as client:
        client.app.state.mark_model = lambda: marker
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        answered = client.post(
            f"/learner/quizzes/{quiz.id}/answers",
            headers=realm.headers(),
            json=[{"question": 1, "text": "To group containers"}],
        )
        levels = client.get("/learner/topics", headers=realm.headers())

    assert answered.json() == [{"question": 1, "right": True, "reason": "It says why."}]
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_an_answer_whose_level_cannot_be_saved_can_be_given_again(realm: Realm):
    check = uuid4()

    def answer(client: TestClient) -> int:
        return client.post(
            f"/learner/quizzes/{check}/answers",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        ).status_code

    with TestClient(create_app(Container()), raise_server_exceptions=False) as client:
        client.portal.call(create_quiz, client.app.state.sessions, _check(check))
        store = client.app.state.store
        client.app.state.store = None
        failed = answer(client)
        client.app.state.store = store
        again = answer(client)
        levels = client.get("/learner/topics", headers=realm.headers())

    assert (failed, again) == (500, 200)
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_the_last_two_answers_at_once_record_the_result_once(realm: Realm):
    memory = RememberingStore()
    container = Container()
    container.clients.memory.override(memory)
    quiz = _check(uuid4()).model_copy(
        update={"type": QuizType.full, "questions": (CHOICE, CHOICE)}
    )

    async def answer_both(app: object) -> list[int]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://harness"
        ) as client:
            responses = await asyncio.gather(
                *(
                    client.post(
                        f"/learner/quizzes/{quiz.id}/answers",
                        headers=realm.headers(),
                        json=[{"question": question, "choice": 1}],
                    )
                    for question in (1, 2)
                )
            )
        return [response.status_code for response in responses]

    with TestClient(create_app(container)) as client:
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        statuses = client.portal.call(answer_both, client.app)
        levels = client.get("/learner/topics", headers=realm.headers())

    assert statuses == [200, 200]
    assert len(memory.retained) == 1
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_two_answers_to_one_quiz_at_once_count_once(database: Engine, realm: Realm):
    memory = RememberingStore()
    container = Container()
    container.clients.memory.override(memory)
    check = uuid4()

    async def answer_twice(app: object) -> list[int]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://harness"
        ) as client:
            responses = await asyncio.gather(
                *(
                    client.post(
                        f"/learner/quizzes/{check}/answers?dailyLimit=5",
                        headers=realm.headers(),
                        json=[{"question": 1, "choice": choice}],
                    )
                    for choice in (1, 2)
                )
            )
        return sorted(response.status_code for response in responses)

    with TestClient(create_app(container)) as client:
        client.portal.call(create_quiz, client.app.state.sessions, _check(check))
        statuses = client.portal.call(answer_twice, client.app)

    assert statuses == [200, 409]
    assert len(memory.retained) == 1
    with database.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM quiz_responses")).scalar_one()
            == 1
        )


@pytest.mark.usefixtures("snapshot")
def test_a_threads_quizzes_show_what_was_answered_and_no_right_answer_before_that(
    database: Engine, realm: Realm, run_id: UUID
):
    quiz = QuizWrite(
        id=uuid4(),
        user_id=UUID(USER),
        run_id=run_id,
        topic="Pods",
        type=QuizType.full,
        questions=(CHOICE, CHOICE),
    )
    with database.connect() as connection:
        thread = connection.execute(text("SELECT thread_id FROM runs")).scalar_one()
    with TestClient(create_app(Container())) as client:
        client.portal.call(create_quiz, client.app.state.sessions, quiz)

        def listed(chat: UUID = thread, **claims: object) -> httpx.Response:
            return client.get(
                f"/learner/quizzes?thread_id={chat}", headers=realm.headers(**claims)
            )

        def answer(question: int, choice: int) -> httpx.Response:
            return client.post(
                f"/learner/quizzes/{quiz.id}/answers",
                headers=realm.headers(),
                json=[{"question": question, "choice": choice}],
            )

        before = listed()
        first = answer(1, 2)
        partly = listed()
        topics_partly = client.get("/learner/topics", headers=realm.headers())
        second = answer(2, 1)
        done = listed()
        topics_done = client.get("/learner/topics", headers=realm.headers())
        someone_elses = listed(sub=str(uuid4()))
        another_chats = listed(uuid4())

    question = {
        "question": "What does a pod run?",
        "options": ["Containers", "VMs"],
        "answer": None,
    }
    shown = {
        "id": str(quiz.id),
        "runId": str(run_id),
        "topic": "Pods",
        "check": False,
        "questions": [question, question],
        "level": None,
    }
    wrong = {
        "choice": 2,
        "text": None,
        "right": False,
        "reason": "The right answer is “Containers”.",
    }
    right = {"choice": 1, "text": None, "right": True, "reason": "Right."}
    assert before.json() == [shown]
    assert first.json() == [
        {"question": 1, "right": False, "reason": "The right answer is “Containers”."}
    ]
    assert partly.json() == [
        shown | {"questions": [question | {"answer": wrong}, question]}
    ]
    assert topics_partly.json() == []
    assert second.status_code == 200
    assert done.json() == [
        shown
        | {
            "questions": [question | {"answer": wrong}, question | {"answer": right}],
            "level": "new",
        }
    ]
    assert [(topic["topic"], topic["level"]) for topic in topics_done.json()] == [
        ("Pods", "new")
    ]
    assert someone_elses.json() == []
    assert another_chats.json() == []
