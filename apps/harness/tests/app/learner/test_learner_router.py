import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from dependency_injector import providers
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata
from sqlalchemy import Engine, text

from src.app.app import create_app
from src.app.container import Container
from src.core.config import BrowserServer
from src.features.quizzes.enums import QuestionFormat, QuizType
from src.features.quizzes.repository import create_quiz
from src.features.quizzes.schemas import (
    QuizCitationWrite,
    QuizOptionWrite,
    QuizQuestionWrite,
    QuizWrite,
)
from tests.agents.zumi import test_zumi
from tests.agents.zumi.test_capabilities import _spent
from tests.agents.zumi.test_zumi import _app, _call, _run_subject
from tests.app.test_usage_summary import _midnight, _used
from tests.conftest import (
    DATABASE_URL,
    USER,
    Realm,
    ScriptedChatModel,
)
from tests.features.conftest import _rows

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

browser = test_zumi.browser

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
            f"/learner/quizzes/{quiz.id}/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "text": "To group containers"}],
        )
        levels = client.get("/learner/topics", headers=realm.headers())

    assert answered.json() == [{"question": 1, "right": True, "reason": "It says why."}]
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_an_answer_whose_level_cannot_be_saved_can_be_given_again(
    database: Engine, realm: Realm
):
    check = uuid4()

    def answer(client: TestClient) -> int:
        return client.post(
            f"/learner/quizzes/{check}/answers?dailyLimit=5",
            headers=realm.headers(),
            json=[{"question": 1, "choice": 1}],
        ).status_code

    with TestClient(create_app(Container()), raise_server_exceptions=False) as client:
        client.portal.call(create_quiz, client.app.state.sessions, _check(check))
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE topic_expertise RENAME TO gone"))
        failed = answer(client)
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE gone RENAME TO topic_expertise"))
        again = answer(client)
        levels = client.get("/learner/topics", headers=realm.headers())

    assert (failed, again) == (500, 200)
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_the_last_two_answers_at_once_record_the_result_once(realm: Realm):
    container = Container()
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
                        f"/learner/quizzes/{quiz.id}/answers?dailyLimit=5",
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
    assert [topic["level"] for topic in levels.json()] == ["known"]


@pytest.mark.usefixtures("snapshot")
def test_two_answers_to_one_quiz_at_once_count_once(database: Engine, realm: Realm):
    container = Container()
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
                f"/learner/quizzes/{quiz.id}/answers?dailyLimit=5",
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
        ("pods", "fading")
    ]
    assert someone_elses.json() == []
    assert another_chats.json() == []


@pytest.mark.usefixtures("snapshot")
def test_only_a_choice_is_marked_outside_a_run_at_the_daily_limit(
    database: Engine, realm: Realm
):
    quiz = _check(uuid4()).model_copy(
        update={"type": QuizType.full, "questions": (CHOICE, OPEN)}
    )
    _spent(database, "2")
    marker = ScriptedChatModel(replies=[])

    def answer(client: TestClient, *answers: dict[str, object]) -> httpx.Response:
        return client.post(
            f"/learner/quizzes/{quiz.id}/answers?dailyLimit=2",
            headers=realm.headers(),
            json=answers,
        )

    with TestClient(create_app(Container())) as client:
        client.app.state.mark_model = lambda: marker
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        both = answer(
            client,
            {"question": 1, "choice": 1},
            {"question": 2, "text": "To group containers"},
        )
        choice = answer(client, {"question": 1, "choice": 1})
        opened = answer(client, {"question": 2, "text": "To group containers"})

    assert [both.status_code, choice.status_code, opened.status_code] == [402, 200, 402]
    assert opened.json()["detail"] == (
        "You've reached your daily limit of $2.00. You can raise it in Usage, or carry "
        "on after it resets."
    )
    assert marker.requests == []


def _marking(*tool_calls: dict[str, object]) -> AIMessage:
    """What the marking model answers, for 1,000 tokens read and 10,000 written, $0.0051
    in all"""
    return AIMessage(
        "",
        tool_calls=list(tool_calls),
        usage_metadata=UsageMetadata(
            input_tokens=1_000, output_tokens=10_000, total_tokens=11_000
        ),
    )


RIGHT = _marking(
    {"id": "mark", "name": "AnswerMark", "args": {"reason": "Yes.", "right": True}}
)


def _open_quiz(run_id: str | None) -> QuizWrite:
    """A quiz of run_id's with two open questions"""
    return _check(uuid4()).model_copy(
        update={"run_id": run_id, "type": QuizType.full, "questions": (OPEN, OPEN)}
    )


def _mark_open(client: TestClient, realm: Realm, quiz: QuizWrite, question: int) -> int:
    """Answers the open question of the quiz, returning the status"""
    return client.post(
        f"/learner/quizzes/{quiz.id}/answers?dailyLimit=5",
        headers=realm.headers(),
        json=[{"question": question, "text": "To group containers"}],
    ).status_code


@pytest.mark.usefixtures("snapshot")
@pytest.mark.parametrize("ended", [0, 2], ids=["same day", "days later"])
def test_what_marking_costs_counts_today_under_the_run_that_wrote_the_quiz(
    database: Engine, realm: Realm, ended: int
):
    run = _used(database, _midnight(ended), ("sothoth", "gpt-6-luna", 0, 20_000, "0.2"))
    quiz = _open_quiz(run)

    with TestClient(create_app(Container())) as client:
        client.app.state.mark_model = lambda: ScriptedChatModel(replies=[RIGHT])
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        marked = [_mark_open(client, realm, quiz, question) for question in (1, 2)]
        usage = client.get("/usage", headers=realm.headers()).json()

    assert marked == [200, 200]
    assert {day["day"]: day["cost"] for day in usage["days"] if day["cost"]} == (
        {_midnight(0).date().isoformat(): pytest.approx(0.2102)}
        if ended == 0
        else {
            _midnight(ended).date().isoformat(): pytest.approx(0.2),
            _midnight(0).date().isoformat(): pytest.approx(0.0102),
        }
    )
    assert sum(day["runs"] for day in usage["days"]) == (1 if ended == 0 else 2)
    assert [(top["runId"], top["cost"], top["tokens"]) for top in usage["topRuns"]] == [
        (run, pytest.approx(0.2102), 42_000)
    ]
    assert [(m["agent"], m["tokens"]) for m in usage["models"]] == [("sothoth", 42_000)]


@pytest.mark.usefixtures("snapshot")
def test_marking_a_quiz_whose_run_was_deleted_reaches_the_daily_limit(
    database: Engine, realm: Realm
):
    quiz = _open_quiz(None)
    _spent(database, "4.996")

    with TestClient(create_app(Container())) as client:
        client.app.state.mark_model = lambda: ScriptedChatModel(replies=[RIGHT])
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        marked = [_mark_open(client, realm, quiz, question) for question in (1, 2)]

    assert marked == [200, 402]
    assert _rows(
        database,
        "SELECT user_id::text, input_tokens, output_tokens FROM run_model_usage"
        " WHERE run_id = :quiz",
        quiz=str(quiz.id),
    ) == [{"user_id": USER, "input_tokens": 1_000, "output_tokens": 10_000}]


@pytest.mark.usefixtures("snapshot")
def test_a_marking_that_fails_after_the_model_answered_still_counts(
    database: Engine, realm: Realm
):
    quiz = _open_quiz(None)

    with TestClient(create_app(Container()), raise_server_exceptions=False) as client:
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        marked = []
        for reply in (_marking(), RIGHT):
            client.app.state.mark_model = lambda reply=reply: ScriptedChatModel(
                replies=[reply]
            )
            marked.append(_mark_open(client, realm, quiz, 1))
        usage = client.get("/usage", headers=realm.headers()).json()

    assert marked == [500, 200]
    assert usage["days"][-1]["cost"] == pytest.approx(0.0102)


@pytest.mark.usefixtures("snapshot")
def test_marking_inside_a_run_counts_once(
    database: Engine, realm: Realm, browser: BrowserServer
):
    quiz = _open_quiz(None)
    research = ScriptedChatModel(
        replies=[
            _call("read_file", file_path="/quiz/SKILL.md"),
            _call(
                "mark_quiz",
                quiz_id=str(quiz.id),
                answers=[{"question": 1, "text": "To group containers"}],
            ),
            AIMessage("Right."),
        ]
    )

    with _app(ScriptedChatModel(replies=[]), research, browser) as client:
        client.app.state.mark_model.override(
            providers.Object(ScriptedChatModel(replies=[RIGHT]))
        )
        client.portal.call(create_quiz, client.app.state.sessions, quiz)
        run = _run_subject(client, realm, "pods", "To group containers")

    assert _rows(
        database,
        "SELECT run_id, input_tokens, output_tokens FROM run_model_usage"
        " WHERE input_tokens > 0",
    ) == [{"run_id": UUID(run), "input_tokens": 1_000, "output_tokens": 10_000}]
