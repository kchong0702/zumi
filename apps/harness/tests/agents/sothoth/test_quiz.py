import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastmcp.client.client import CallToolResult
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import JsonValue
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.sothoth.middlewares.sources_middleware import SourcesState
from src.agents.sothoth.tools import (
    get_topic_levels_tool,
    mark_quiz_tool,
    write_quiz_tool,
)
from src.core.config import LearnerSettings, QuizSettings
from src.features.quizzes.learner_model import Level, get_levels, record_quiz
from src.features.sources.enums import SourceKind
from src.features.sources.schemas import SourceRead
from src.shared.author.enums import Author
from tests.conftest import (
    DATABASE_URL,
    USER,
    ScriptedChatModel,
    topic_tags,
)

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SOURCE = "src_aaaaaaaaaaaa"

READ = SourceRead(
    run_id=uuid4(),
    source_id=uuid4(),
    version=1,
    snapshot_id=SOURCE,
    hash=SOURCE,
    kind=SourceKind.page,
    address="https://example.org/pods",
    normalized_address="https://example.org/pods",
    found_by=Author.agent,
    title=None,
    author=None,
    licence=None,
    doi=None,
    text="Pods run containers.\nEach pod gets an IP.",
    read_at=datetime.now(UTC),
)


class _Reader:
    async def reads(self) -> list[SourceRead]:
        """The one source the run read"""
        return [READ]

    async def snapshots(self) -> dict[str, list[str]]:
        """Two lines of one snapshot the run read"""
        return {SOURCE: ["Pods run containers.", "Each pod gets an IP."]}


@pytest.fixture
def snapshot(database: Engine) -> None:
    """Keeps the version of the source _Reader read in the ledger"""
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO research_snapshots (id, hash, kind, text) "
                "VALUES (:id, :id, 'page', 'Pods run containers.')"
            ),
            {"id": SOURCE},
        )
        connection.execute(
            text(
                "INSERT INTO research_sources (id, normalized_address, address) "
                "VALUES (:id, :address, :address)"
            ),
            {"id": READ.source_id, "address": READ.address},
        )
        connection.execute(
            text(
                "INSERT INTO research_source_versions (source_id, version, "
                "snapshot_id) VALUES (:id, 1, :snapshot)"
            ),
            {"id": READ.source_id, "snapshot": SOURCE},
        )


def _call(name: str, **args: object) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": name}])


def _choice(correct: list[bool], citations: str) -> dict[str, object]:
    return {
        "kind": "choice",
        "question": "What does a pod run?",
        "options": [
            {"text": text, "correct": right}
            for text, right in zip(["Containers", "VMs", "Nodes"], correct, strict=True)
        ],
        "citations": citations,
    }


OPEN = {
    "kind": "open",
    "question": "What does each pod get?",
    "reference_answer": "Its own IP address.",
    "citations": f"[{SOURCE}:2]",
}


class _Hindsight:
    def __init__(self) -> None:
        """Hindsight that keeps every retain"""
        self.retained: list[dict[str, JsonValue]] = []

    async def retain(self, args: dict[str, JsonValue]) -> CallToolResult:
        """Keeps args"""
        self.retained.append(args)
        return CallToolResult(content=[], structured_content=None, meta=None, data=None)


def _graph(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    model: ScriptedChatModel,
    marker: ScriptedChatModel,
    hindsight: _Hindsight,
    *labels: str,
):
    return create_agent(
        model,
        [
            write_quiz_tool(
                sessions,
                UUID(USER),
                run_id,
                _Reader(),
                QuizSettings(),
                3,
                lambda: ScriptedChatModel(replies=[topic_tags(labels)]),
                LearnerSettings(),
            ),
            mark_quiz_tool(
                sessions,
                hindsight.retain,
                UUID(USER),
                lambda: marker,
                QuizSettings(),
                LearnerSettings(),
            ),
        ],
        state_schema=SourcesState,
        checkpointer=InMemorySaver(),
    )


def _tool_results(result: dict) -> list[str]:
    return [m.text for m in result["messages"] if isinstance(m, ToolMessage)]


@pytest.mark.usefixtures("snapshot")
async def test_a_requested_quiz_is_checked_saved_on_its_label_and_its_result_kept(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    hindsight = _Hindsight()
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_quiz",
                topic="Pods",
                questions=[_choice([True, True, False], f"[{SOURCE}:9]")],
            ),
            _call(
                "write_quiz",
                topic="Pods",
                questions=[_choice([True, False, False], f"[{SOURCE}:1]"), OPEN],
            ),
            AIMessage("Your quiz on pods is ready."),
        ]
    )
    marker = ScriptedChatModel(
        replies=[_call("AnswerMark", reason="It says the pod gets an IP.", right=True)]
    )
    graph = _graph(sessions, run_id, model, marker, hindsight, "Kubernetes pods")
    config = {"configurable": {"thread_id": "t"}}

    first = await graph.ainvoke({"messages": [HumanMessage("Quiz me on pods")]}, config)
    refused, saved = _tool_results(first)
    assert "The quiz isn't sound:" in refused
    assert "Question 1 has 2 correct options; give it exactly one." in refused
    assert f"names a line {SOURCE} doesn't have" in refused
    shown = json.loads(saved)
    assert shown["topic"] == "kubernetes pods"
    assert shown["questions"] == [
        {
            "number": 1,
            "question": "What does a pod run?",
            "options": ["Containers", "VMs", "Nodes"],
        },
        {"number": 2, "question": "What does each pod get?"},
    ]
    assert "correct" not in saved and "Its own IP" not in saved

    model.replies.extend(
        [
            _call(
                "mark_quiz",
                quiz_id=shown["quiz_id"],
                answers=[
                    {"question": 1, "choice": 1},
                    {"question": 2, "text": "an IP"},
                ],
            ),
            AIMessage("Both right."),
        ]
    )
    second = await graph.ainvoke(
        {"messages": [HumanMessage("1: Containers, 2: an IP")]},
        config,
    )
    marks = _tool_results(second)[-1]
    assert marks.splitlines() == [
        "1. right: Right.",
        "2. right: It says the pod gets an IP.",
        "Recorded: passed, on kubernetes pods, with 2 of 2 right.",
    ]
    [level] = await get_levels(
        sessions, UUID(USER), ["Kubernetes pods"], datetime.now(UTC), LearnerSettings()
    )
    assert level.level == Level.known
    assert hindsight.retained == [
        {
            "content": "The user got 2 of 2 right in a quiz on kubernetes pods.",
            "document_id": f"quiz-{shown['quiz_id']}",
        }
    ]

    model.replies.extend(
        [
            _call(
                "mark_quiz",
                quiz_id=shown["quiz_id"],
                answers=[{"question": 1, "choice": 2}, {"question": 2, "text": "x"}],
            ),
            AIMessage("Done."),
        ]
    )
    third = await graph.ainvoke({"messages": [HumanMessage("Again")]}, config)
    assert f"Quiz {shown['quiz_id']} was already answered." in _tool_results(third)[-1]
    assert len(hindsight.retained) == 1


@pytest.mark.usefixtures("snapshot")
async def test_a_wrong_choice_fails_the_quiz_and_gives_the_right_option(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_quiz",
                topic="Pods",
                questions=[_choice([False, True, False], f"[{SOURCE}:1]")],
                check=True,
            ),
            AIMessage("Optional check question below."),
        ]
    )
    graph = _graph(
        sessions,
        run_id,
        model,
        ScriptedChatModel(replies=[]),
        _Hindsight(),
    )
    config = {"configurable": {"thread_id": "t"}}
    first = await graph.ainvoke({"messages": [HumanMessage("What is a pod?")]}, config)
    quiz_id = json.loads(_tool_results(first)[0])["quiz_id"]
    model.replies.extend(
        [
            _call("mark_quiz", quiz_id=quiz_id, answers=[{"question": 1, "choice": 1}]),
            AIMessage("Not quite."),
        ]
    )
    second = await graph.ainvoke({"messages": [HumanMessage("Containers")]}, config)
    assert _tool_results(second)[-1].splitlines() == [
        "1. wrong: The right answer is “VMs”.",
        "Recorded: not passed, on pods, with 0 of 1 right.",
    ]
    [level] = await get_levels(
        sessions,
        UUID(USER),
        ["Pods"],
        datetime.now(UTC) + timedelta(days=1),
        LearnerSettings(),
    )
    assert level.level == Level.fading


@pytest.mark.usefixtures("snapshot")
async def test_a_quiz_answered_in_parts_is_recorded_and_retained_with_its_last_answer(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID
):
    hindsight = _Hindsight()
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_quiz",
                topic="Pods",
                questions=[_choice([True, False, False], f"[{SOURCE}:1]"), OPEN],
            ),
            AIMessage("Your quiz on pods is ready."),
        ]
    )
    marker = ScriptedChatModel(
        replies=[_call("AnswerMark", reason="It names no IP.", right=False)] * 2
    )
    graph = _graph(sessions, run_id, model, marker, hindsight)
    config = {"configurable": {"thread_id": "t"}}
    first = await graph.ainvoke({"messages": [HumanMessage("Quiz me")]}, config)
    quiz_id = json.loads(_tool_results(first)[0])["quiz_id"]
    choice = {"question": 1, "choice": 1}
    words = {"question": 2, "text": "A name"}

    results = []
    for answers in ([choice], [choice, words], [words]):
        model.replies.extend(
            [_call("mark_quiz", quiz_id=quiz_id, answers=answers), AIMessage("Done.")]
        )
        marked = await graph.ainvoke({"messages": [HumanMessage("Mark it")]}, config)
        levels = await get_levels(
            sessions, UUID(USER), None, datetime.now(UTC), LearnerSettings()
        )
        results.append(
            (_tool_results(marked)[-1], len(levels), len(hindsight.retained))
        )

    assert results == [
        (
            (
                "1. right: Right.\n"
                "Recorded on pods: the quiz still has unanswered questions."
            ),
            0,
            0,
        ),
        (
            (
                f"Some of these questions of quiz {quiz_id} were already answered. "
                "Only these have no answer yet: 2."
            ),
            0,
            0,
        ),
        (
            (
                "2. wrong: It names no IP. The right answer is “Its own IP address.”\n"
                "Recorded: not passed, on pods, with 1 of 2 right."
            ),
            1,
            1,
        ),
    ]


async def test_topic_levels_name_the_questions_topics_from_the_users_own(
    sessions: async_sessionmaker[AsyncSession],
):
    await record_quiz(
        sessions,
        UUID(USER),
        "Kubernetes pods",
        True,
        datetime.now(UTC),
        LearnerSettings(),
    )
    labeler = ScriptedChatModel(
        replies=[topic_tags(["Kubernetes pods", "Pod networking"]), topic_tags()]
    )
    tool = get_topic_levels_tool(
        sessions, UUID(USER), lambda: labeler, LearnerSettings()
    )

    named = await tool.ainvoke({"question": "How does a pod get its IP?"})
    none = await tool.ainvoke({"question": "Thanks!"})

    assert named == "- kubernetes pods: known\n- pod networking: new"
    assert "kubernetes pods" in labeler.requests[0][-1].text
    assert none == "The question names no topic to learn."
