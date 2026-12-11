from collections.abc import Callable
from functools import cache
from pathlib import Path
from string import Template

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from src.agents.prompt import read_prompt
from src.infrastructure.sources import SOURCES
from src.infrastructure.wiki import Conflict


@cache
def _redo_prompt() -> Template:
    """What the model is asked to redo an edit with"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


async def redo_edit(model: Callable[[], BaseChatModel], conflict: Conflict) -> str:
    """The page with the run's edit redone on its current text, as a new chat model
    from model writes it; a snapshot stays as it is now, or as the run left it when
    it is gone now"""
    if conflict.path.split("/")[0] == SOURCES:
        return conflict.current or conflict.edited
    reply = await model().ainvoke(
        [
            HumanMessage(
                _redo_prompt().substitute(
                    path=conflict.path,
                    before=conflict.before,
                    edited=conflict.edited,
                    current=conflict.current,
                )
            )
        ]
    )
    return reply.text
