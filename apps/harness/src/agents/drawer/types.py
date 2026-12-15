from typing import NotRequired

from langchain.agents.middleware import AgentState


class DrawerState(AgentState):
    drawing: NotRequired[str | None]
    """The last render as a .drawio.svg when it passed every check, else None"""

    renders: NotRequired[int]
    """How many times the drawer rendered"""
