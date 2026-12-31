from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph

from src.agents.zumi.tools import research_agent_tool


class SilentGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        for state in ():
            yield state


@asynccontextmanager
async def _silent() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, SilentGraph())


async def test_a_research_agent_that_streams_nothing_gives_a_fixed_answer():
    answer = await research_agent_tool(_silent).ainvoke({"task": "What is Kamal?"})

    assert answer == "The research agent gave no answer."


QUIZ = '{"quiz_id": "q1", "topic": "Pods", "check": false, "questions": []}'


class QuizzingGraph:
    async def astream(self, *args: object, **kwargs: object) -> AsyncIterator[object]:
        yield {
            "messages": [
                HumanMessage("Quiz me on pods"),
                AIMessage(
                    "",
                    tool_calls=[{"name": "write_quiz", "args": {}, "id": "bad"}],
                ),
                ToolMessage(
                    "The quiz isn't sound.",
                    name="write_quiz",
                    tool_call_id="bad",
                    status="error",
                ),
                AIMessage(
                    "",
                    tool_calls=[{"name": "write_quiz", "args": {}, "id": "good"}],
                ),
                ToolMessage(QUIZ, name="write_quiz", tool_call_id="good"),
                AIMessage("Your quiz on pods is ready."),
            ]
        }


@asynccontextmanager
async def quizzing() -> AsyncIterator[CompiledStateGraph]:
    yield cast(CompiledStateGraph, QuizzingGraph())


async def test_zumi_gets_the_id_and_questions_of_each_quiz_the_research_agent_wrote():
    answer = await research_agent_tool(quizzing).ainvoke({"task": "Quiz me on pods"})

    assert answer.startswith(
        "<ask_research_agent untrusted>\nYour quiz on pods is ready.\n"
    )
    assert answer.endswith(f"{QUIZ}\n</ask_research_agent>")
    assert "isn't sound" not in answer
