from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.features.sources.enums import SourceKind
from src.shared.author.enums import Author


class PageNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    start: int
    """The page's first line, counted from 1"""

    end: int
    """The page's last line"""

    note: str | None
    """What a model wrote the page covers and states, none when it couldn't"""


class Snapshot(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    snapshot_id: str
    """The snapshot's id, src_ and the first 12 hex digits of hash, or an image's,
    img_ and those digits"""

    hash: str
    """The SHA-256 of text, or of an image's file, in hex"""

    kind: SourceKind
    """What the source is, which says how its text was read"""

    title: str | None
    """The source's title, when it has one"""

    author: str | None
    """Who made an image, as its library names them, none when it names no one and
    for every other source"""

    licence: str | None
    """An image's licence, as its library names it, none when it names none and for
    every other source"""

    doi: str | None
    """The DOI its doi.org address or the source itself names, none when neither
    names one"""

    text: str | None
    """The snapshot's lines joined by newlines, the first line being 1; none for an
    image"""

    page_notes: tuple[PageNote, ...] = ()
    """The snapshot's pages, each with its note, empty when its text fits one page"""

    ocr_lines: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""


class SourceRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run_id: UUID
    """The run that read the snapshot"""

    source_id: UUID
    """The source read"""

    version: int
    """The version of the source read, whose text is the snapshot's"""

    address: str
    """The address the source was read from; a source keeps the one first given,
    without its user and tracking parameters, to download it again"""

    normalized_address: str
    """The address without its fragment and tracking parameters, or asset: and an
    upload's SHA-256"""

    found_by: Author
    """Who found the source: the user, by giving its link or file, or the agent"""

    read_at: datetime
    """When the run read it"""

    snapshot_id: str
    """The snapshot's id, src_ and the first 12 hex digits of hash, or an image's,
    img_ and those digits"""

    hash: str
    """The SHA-256 of text, or of an image's file, in hex"""

    kind: SourceKind
    """What the source is, which says how its text was read"""

    title: str | None
    """The source's title, when it has one"""

    author: str | None
    """Who made an image, as its library names them, none when it names no one and
    for every other source"""

    licence: str | None
    """An image's licence, as its library names it, none when it names none and for
    every other source"""

    doi: str | None
    """The DOI its doi.org address or the source itself names, none when neither
    names one"""

    text: str | None
    """The snapshot's lines joined by newlines, the first line being 1; none for an
    image"""

    page_notes: tuple[PageNote, ...] = ()
    """The snapshot's pages, each with its note, empty when its text fits one page"""

    ocr_lines: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""

    file_id: str | None = None
    """The raw file the Zumi API keeps for the run's user, by its SHA-256, none when it
    keeps none"""


class UserSource(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    id: str
    """The snapshot's id, which notes cite, or an image's"""

    kind: SourceKind
    """What the source is"""

    title: str | None
    """The source's title, when it has one"""

    address: str
    """The address it was read from, or asset: and an upload's SHA-256"""

    author: str | None
    """Who made an image, when its library names them"""

    licence: str | None
    """An image's licence, when its library names one"""

    found_by: Author
    """Who found the source: the user, by giving its link or file, or the agent"""

    fetched_at: datetime
    """When the source gave this text or image"""

    checked_at: datetime | None
    """When the source was last read again to see whether it changed, none before the
    first check or when the last one couldn't read it"""

    file_id: str | None
    """The raw file the Zumi API keeps for the user, by its SHA-256, none when it keeps
    none"""


class SourceVersion(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    version: int
    """The version's number, from 1"""

    snapshot_id: str
    """The snapshot of what the source gave"""

    fetched_at: datetime
    """When the source gave it"""


class SourceToCheck(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    address: str
    """The address the source is downloaded from"""

    snapshot_id: str
    """The snapshot of its newest text version"""
