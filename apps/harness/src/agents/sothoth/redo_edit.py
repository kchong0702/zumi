from collections.abc import Callable
from functools import cache
from pathlib import Path, PurePosixPath
from string import Template

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from src.agents.prompt import read_prompt
from src.infrastructure.sources import SOURCES, cited, holds_snapshot
from src.infrastructure.wiki import Conflict, WikiFailed, escaped


@cache
def _redo_prompt() -> Template:
    """What the model is asked to redo an edit with"""
    return Template(read_prompt(Path(__file__).with_suffix(".md")))


async def redo_edit(
    model: Callable[[], BaseChatModel], wiki: Path, conflict: Conflict
) -> str:
    """The page with the run's edit redone on its current text, as a new chat model
    from model writes it; a snapshot keeps the version whose lines hash to its id,
    the current one first, and one deleted now comes back only when a page in the
    checkout at wiki cites it; the page's name reaches the model with each byte of it
    that isn't UTF-8 escaped; raises WikiFailed when the model's reply is cut at its
    max_tokens"""
    if conflict.path.split("/")[0] == SOURCES:
        snapshot_id = PurePosixPath(conflict.path).stem
        if not conflict.current:
            return conflict.edited if snapshot_id in cited(wiki, "") else ""
        return next(
            (
                page
                for page in (conflict.current, conflict.edited)
                if holds_snapshot(page, snapshot_id)
            ),
            conflict.current,
        )
    reply = await model().ainvoke(
        [
            HumanMessage(
                _redo_prompt().substitute(
                    path=escaped(conflict.path),
                    before=conflict.before,
                    edited=conflict.edited,
                    current=conflict.current,
                )
            )
        ]
    )
    if reply.response_metadata.get("normalized_finish_reason") == "length":
        raise WikiFailed("The merge model's page was cut off at its max_tokens")
    return reply.text
