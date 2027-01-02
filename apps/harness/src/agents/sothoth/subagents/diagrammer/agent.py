import operator
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, NotRequired

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from src.agents.prompt import read_prompt


def _latest(_: str | None, drawing: str | None) -> str | None:
    """The later render's drawing"""
    return drawing


class DiagrammerState(AgentState):
    drawing: NotRequired[Annotated[str | None, _latest]]
    """The last render as a .drawio.svg when it passed every check, else None"""

    renders: NotRequired[Annotated[int, operator.add]]
    """How many times the diagrammer rendered"""


def diagrammer(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    middleware: Sequence[AgentMiddleware],
    recursion_limit: int | None,
) -> CompiledStateGraph:
    """The diagrammer, which draws one diagram spec with tools on model"""
    return create_agent(
        model,
        tools=tools,
        system_prompt=read_prompt(Path(__file__).parent / "prompts/system.md"),
        middleware=middleware,
        state_schema=DiagrammerState,
        name="diagrammer",
    ).with_config(recursion_limit=recursion_limit)
