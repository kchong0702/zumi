from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager
from functools import partial, update_wrapper
from typing import Any, NotRequired

from ag_ui_langgraph import CustomEventNames
from langchain.agents.middleware import AgentState
from langchain.tools import ToolRuntime
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import (
    AnyMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    get_notification_metadata,
)
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.errors import GraphBubbleUp
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import ConfigDict, Field, create_model
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.middlewares import named_pictures
from src.features.quizzes.quizzes import WRITE_QUIZ
from src.infrastructure.sources import links

QUIZ_WRITTEN = "The research agent wrote this quiz, which the user sees:"
"""What starts each quiz the research agent wrote, after its answer to Zumi"""

OpenResearchAgent = Callable[[], AbstractAsyncContextManager[CompiledStateGraph]]
"""Opens the research agent's graph for one task as the caller"""


class ResearchCallState(AgentState):
    notes: NotRequired[dict[str, list[str] | None]]
    """The wiki pages the last research call wrote, sentence by sentence"""

    saved_notes: NotRequired[dict[str, list[str] | None]]
    """The notes as the last research call saved them"""

    answer_to_save: NotRequired[str | None]
    """An earlier answer of the research agent's that the user asked to save as a note
    with the app's Save to wiki action, none otherwise"""


def user_links(messages: Sequence[AnyMessage]) -> list[str]:
    """The canonical addresses of the links and uploaded files' references in the
    messages the user typed"""
    return sorted(
        {
            link
            for message in messages
            if isinstance(message, HumanMessage)
            and get_notification_metadata(message) is None
            for link in links(message.text)
        }
    )


@asynccontextmanager
async def run_research_agent(
    open_research_agent: OpenResearchAgent,
    task: str,
    pictures: list[dict],
    pasted_links: list[str],
    answer_to_save: str | None,
) -> AsyncGenerator[AsyncIterator[tuple[tuple[str, ...], dict[str, Any]]]]:
    """The research agent's state, and its agent's, after each step as it answers
    task with pictures, given pasted_links and the answer to save. Namespaces start
    with the namespace of the graph that called it"""
    async with (
        open_research_agent() as graph,
        aclosing(
            graph.astream(
                {
                    "messages": [
                        HumanMessage([{"type": "text", "text": task}, *pictures])
                    ],
                    "pasted_links": pasted_links,
                    "answer_to_save": answer_to_save,
                },
                {"metadata": {"lc_agent_name": "research-agent"}},
                stream_mode="values",
                subgraphs=True,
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


async def _ask_research_agent(
    open_research_agent: OpenResearchAgent, task: str, runtime: ToolRuntime
) -> Command:
    """Hands a question to the research agent, which researches it and answers with
    the sources it cites, and each quiz it wrote. It sees only task, nothing else of
    this conversation"""
    shared: dict[str, Any] = {}
    answer = "The research agent gave no answer."
    root: tuple[str, ...] | None = None
    try:
        async with run_research_agent(
            open_research_agent,
            task,
            named_pictures(runtime.state["messages"], task),
            pasted_links=user_links(runtime.state["messages"]),
            answer_to_save=runtime.state.get("answer_to_save"),
        ) as states:
            async for namespace, state in states:
                if root is None:
                    root = namespace
                depth = len(namespace) - len(root)
                if depth > 1:
                    continue
                latest = shared | {
                    key: state[key] for key in ("notes", "saved_notes") if key in state
                }
                if latest != shared:
                    shared = latest
                    await adispatch_custom_event(
                        CustomEventNames.ManuallyEmitState, shared
                    )
                if depth == 0:
                    answer = AGENT_TRUST.wrap_untrusted(
                        "ask_research_agent",
                        "\n\n".join(
                            [
                                state["messages"][-1].text,
                                *written_quizzes(state["messages"]),
                            ]
                        ),
                        Origin.AI,
                    )
    except GraphBubbleUp:
        raise
    except Exception as error:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        f"The research agent failed: {error}",
                        tool_call_id=runtime.tool_call_id,
                        status="error",
                    )
                ],
                **{
                    key: shared["saved_notes"]
                    for key in ("notes", "saved_notes")
                    if "saved_notes" in shared
                },
            }
        )
    return Command(
        update={
            "messages": [ToolMessage(answer, tool_call_id=runtime.tool_call_id)],
            "notes": shared.get("notes", {}),
            "saved_notes": shared.get("saved_notes", {}),
        }
    )


def research_agent_tool(open_research_agent: OpenResearchAgent) -> BaseTool:
    """ask_research_agent, which runs the research agent on one task"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_ask_research_agent, open_research_agent), _ask_research_agent
        ),
        name="ask_research_agent",
        args_schema=create_model(
            "AskResearchAgentArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            task=(
                str,
                Field(
                    description="The whole question, with everything the research agent needs to answer it"
                ),
            ),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
    )
