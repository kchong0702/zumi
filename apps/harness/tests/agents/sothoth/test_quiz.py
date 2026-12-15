import json
from datetime import UTC, datetime
from uuid import UUID

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents.learner import Level, get_levels
from src.agents.sothoth.sources_middleware import SourcesState
from src.agents.sothoth.tools import mark_quiz_tool, write_quiz_tool
from src.core.config import LearnerSettings, QuizSettings
from tests.conftest import DATABASE_URL, USER, RememberingStore, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SOURCE = "src_aaaaaaaaaaaa"


class _Reader:
    async def snapshots(self, scope_id: str) -> dict[str, list[str]]:
        """Two lines of one snapshot, read by the research call scope"""
        return (
            {SOURCE: ["Pods run containers.", "Each pod gets an IP."]}
            if scope_id == "scope"
            else {}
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


def _graph(
    engine: AsyncEngine,
    model: ScriptedChatModel,
    marker: ScriptedChatModel,
    store: InMemoryStore,
    memory: RememberingStore,
):
    return create_agent(
        model,
        [
            write_quiz_tool(lambda: store, UUID(USER), _Reader(), QuizSettings(), 3),
            mark_quiz_tool(
                engine,
                lambda: store,
                UUID(USER),
                lambda: marker,
                QuizSettings(),
                LearnerSettings(),
                memory,
            ),
        ],
        state_schema=SourcesState,
        checkpointer=InMemorySaver(),
    )


def _tool_results(result: dict) -> list[str]:
    return [m.text for m in result["messages"] if isinstance(m, ToolMessage)]


async def test_a_requested_quiz_is_checked_saved_and_its_answers_update_the_learner_model(
    engine: AsyncEngine,
):
    store = InMemoryStore()
    memory = RememberingStore()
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
    graph = _graph(engine, model, marker, store, memory)
    config = {"configurable": {"thread_id": "t"}}

    first = await graph.ainvoke(
        {"messages": [HumanMessage("Quiz me on pods")], "scope_id": "scope"}, config
    )
    refused, saved = _tool_results(first)
    assert "The quiz isn't sound:" in refused
    assert "Question 1 has 2 correct options; give it exactly one." in refused
    assert f"names a line {SOURCE} doesn't have" in refused
    shown = json.loads(saved)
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
        {"messages": [HumanMessage("1: Containers, 2: an IP")], "scope_id": "scope"},
        config,
    )
    marks = _tool_results(second)[-1]
    assert marks.splitlines() == [
        "1. right: Right.",
        "2. right: It says the pod gets an IP.",
        "Recorded: passed, on Pods.",
    ]
    [level] = await get_levels(
        store,
        UUID(USER),
        ["Pods"],
        datetime.now(UTC),
        LearnerSettings(),
        thread_id=None,
    )
    assert level.level == Level.known
    assert memory.retained[0][1].startswith(
        "Quiz result: the user passed a question on Pods"
    )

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
    third = await graph.ainvoke(
        {"messages": [HumanMessage("Again")], "scope_id": "scope"}, config
    )
    assert f"Quiz {shown['quiz_id']} was already answered." in _tool_results(third)[-1]


async def test_a_wrong_choice_fails_the_quiz_and_gives_the_right_option(
    engine: AsyncEngine,
):
    store = InMemoryStore()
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
        engine, model, ScriptedChatModel(replies=[]), store, RememberingStore()
    )
    config = {"configurable": {"thread_id": "t"}}
    first = await graph.ainvoke(
        {"messages": [HumanMessage("What is a pod?")], "scope_id": "scope"}, config
    )
    quiz_id = json.loads(_tool_results(first)[0])["quiz_id"]
    model.replies.extend(
        [
            _call("mark_quiz", quiz_id=quiz_id, answers=[{"question": 1, "choice": 1}]),
            AIMessage("Not quite."),
        ]
    )
    second = await graph.ainvoke(
        {"messages": [HumanMessage("Containers")], "scope_id": "scope"}, config
    )
    assert _tool_results(second)[-1].splitlines() == [
        "1. wrong: The right option is 2: VMs",
        "Recorded: not passed, on Pods.",
    ]
    [level] = await get_levels(
        store,
        UUID(USER),
        ["Pods"],
        datetime.now(UTC),
        LearnerSettings(),
        thread_id=None,
    )
    assert level.level == Level.new
