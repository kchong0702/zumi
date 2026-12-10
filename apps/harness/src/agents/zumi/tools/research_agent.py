from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from functools import partial, update_wrapper

from langchain_core.messages import HumanMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.errors import GraphBubbleUp
from langgraph.graph.state import CompiledStateGraph
from pydantic import ConfigDict, Field, create_model

OpenResearchAgent = Callable[
    [str | None], AbstractAsyncContextManager[CompiledStateGraph]
]
"""Opens the research agent's graph for one task, given the caller's access token"""


async def run_research_agent(
    open_research_agent: OpenResearchAgent, task: str, deep: bool
) -> str:
    """The research agent's final answer to task, given task as its only message and
    told to research deeply when deep"""
    async with open_research_agent(None) as graph:
        result = await graph.ainvoke(
            {"messages": [HumanMessage(task)], "deep_research": deep},
            {"metadata": {"lc_agent_name": "research-agent"}},
        )
    return result["messages"][-1].text


async def _ask_research_agent(open_research_agent: OpenResearchAgent, task: str) -> str:
    """Hands a question to the research agent, which researches it and answers with
    the sources it cites. It sees only task, nothing else of this conversation"""
    try:
        return await run_research_agent(open_research_agent, task, deep=False)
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
