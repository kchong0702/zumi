from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager
from functools import partial, update_wrapper
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.errors import GraphBubbleUp
from langgraph.graph.state import CompiledStateGraph
from pydantic import ConfigDict, Field, create_model
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.learner.quizzes import WRITE_QUIZ

QUIZ_WRITTEN = "The research agent wrote this quiz, which the user sees:"
"""What starts each quiz the research agent wrote, after its answer to Zumi"""

OpenResearchAgent = Callable[[], AbstractAsyncContextManager[CompiledStateGraph]]
"""Opens the research agent's graph for one task as the caller"""


@asynccontextmanager
async def run_research_agent(
    open_research_agent: OpenResearchAgent,
    task: str,
    pasted_links: list[str],
    answer_to_save: str | None,
) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
    """The research agent's state after each step as it answers task, given task as its
    only message, the links the user gave as pasted_links and the answer to save"""
    async with (
        open_research_agent() as graph,
        aclosing(
            graph.astream(
                {
                    "messages": [HumanMessage(task)],
                    "pasted_links": pasted_links,
                    "answer_to_save": answer_to_save,
                },
                {"metadata": {"lc_agent_name": "research-agent"}},
                stream_mode="values",
            )
        ) as states,
    ):
        yield states


def written_quizzes(messages: list[BaseMessage]) -> list[str]:
    """What Zumi is told of each quiz write_quiz saved in messages: its id and
    numbered questions, without the answers"""
    return [
        f"{QUIZ_WRITTEN} {message.text}"
        for message in messages
        if isinstance(message, ToolMessage)
        and message.name == WRITE_QUIZ
        and message.status == "success"
    ]


async def _ask_research_agent(open_research_agent: OpenResearchAgent, task: str) -> str:
    """Hands a question to the research agent, which researches it and answers with
    the sources it cites, and each quiz it wrote. It sees only task, nothing else of
    this conversation"""
    try:
        answer = "The research agent gave no answer."
        async with run_research_agent(
            open_research_agent,
            task,
            pasted_links=[],
            answer_to_save=None,
        ) as states:
            async for state in states:
                answer = AGENT_TRUST.wrap(
                    "ask_research_agent",
                    "\n\n".join(
                        [
                            state["messages"][-1].text,
                            *written_quizzes(state["messages"]),
                        ]
                    ),
                    Origin.ai,
                )
        return answer
    except GraphBubbleUp:
        raise
    except Exception as error:
        raise ToolException(f"The research agent failed: {error}") from error


def research_agent_tool(open_research_agent: OpenResearchAgent) -> BaseTool:
    """ask_research_agent, which runs the research agent on one task"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_ask_research_agent, open_research_agent), _ask_research_agent
        ),
        name="ask_research_agent",
        args_schema=create_model(
            "AskResearchAgentArgs",
            __config__=ConfigDict(extra="forbid"),
            task=(
                str,
                Field(
                    description="The whole question, with everything the research agent needs to answer it"
                ),
            ),
        ),
        handle_tool_error=True,
    )
