import operator
from typing import Annotated, NotRequired

from langchain.agents.middleware import AgentState


def _latest(_: str | None, drawing: str | None) -> str | None:
    """The later render's drawing"""
    return drawing


class DrawerState(AgentState):
    drawing: NotRequired[Annotated[str | None, _latest]]
    """The last render as a .drawio.svg when it passed every check, else None"""

    renders: NotRequired[Annotated[int, operator.add]]
    """How many times the drawer rendered"""
