from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Checkout(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    path: Path
    """The run's working tree of its user's wiki"""

    index: Path
    """The run's SQLite search index of the working tree's pages"""

    base: str | None
    """The commit the working tree started from, none for a new wiki"""


class PageHit(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    path: str
    """The page, relative to the wiki's root"""

    snippet: str
    """The part of the page that matched, with the matches inside [ and ]"""

    links: tuple[str, ...]
    """The pages it names in [[wikilinks]], as written"""

    linked_from: tuple[str, ...]
    """The pages whose [[wikilinks]] name it, by its path or its file name"""


class Unsaved(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    reason: Literal["ignored", "file", "folder"]
    """What keeps the run from saving a page: the wiki's ignore rules, a file where
    one of its folders would be, or a folder where it would be"""

    path: str
    """The page, or the file or folder in its way, by its path from the wiki's root"""
