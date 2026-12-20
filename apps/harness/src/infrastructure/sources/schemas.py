from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from src.features.sources.enums import SourceKind
from src.features.sources.schemas import Snapshot
from src.infrastructure.sources.lines import flat


class Downloaded(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    final_url: str
    """The address the file came from after redirects"""

    status: int
    """The HTTP status the server answered"""

    media_type: str
    """The file's media type, such as text/html, without its parameters"""

    content: bytes
    """The file as the server sent it, empty when it answered 304 Not Modified"""

    etag: str | None = None
    """The ETag the server sent, none when it sent none"""

    last_modified: str | None = None
    """The Last-Modified the server sent, none when it sent none"""


class Extracted(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: SourceKind
    """What the source is"""

    lines: tuple[str, ...]
    """The source's text split once: sentences, table rows, code lines or captions,
    each on one line"""

    title: str | None = None
    """The source's title, when it has one"""

    machine_read: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""

    doi: str | None = None
    """The DOI the source names for itself, such as a page's citation_doi"""


class Citation(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    source_id: str
    """The cited snapshot's id, such as src_7f3a9c2e81b4"""

    first: int
    """The first cited line, counted from 1"""

    last: int
    """The last cited line, the first one when it cites one"""

    written: str
    """The citation as the answer writes it, such as [src_7f3a9c2e81b4:12-13]"""


class ResultCitation(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    run: int
    """The cited experiment run's id, 12 for run_12"""

    metric: str
    """The cited metric, as the run's metrics.json names it"""

    written: str
    """The citation as the answer writes it, such as [run_12:accuracy]"""

    alone: bool
    """Whether it stands alone, with nothing typed next to it that its value, written
    before it, could be read with"""

    plain: bool
    """Whether it stands alone and markdown shows its value as plain text of a
    paragraph or a table cell, where nothing can strike, hide or redraw it"""


class Claim(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    text: str
    """The sentence, or the fenced code block, as the answer writes it"""

    end: int
    """Where it ends in the answer, before the spaces after it"""

    citations: tuple[Citation, ...]
    """The citations written in it as [src_<id>:<line>] or [src_<id>:<first>-<last>]"""

    results: tuple[ResultCitation, ...]
    """The experiment results cited in it as [run_<id>:<metric>]"""

    numbers: tuple[str, ...]
    """The numbers it writes outside citations, code and web addresses, but for an
    ordered list's"""

    stray_ids: tuple[str, ...]
    """The source ids, and the brackets written like a citation of a source or a
    result, it writes outside such a citation, inline code and web addresses"""

    direction_controls: tuple[str, ...]
    """The bidirectional controls, such as U+202E or &rlm;, written from the end of the
    claim before it, or the answer's start, to its end, or the answer's end for the
    last, code included"""


class FoundImage(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    library: Literal["commons", "openverse"]
    """The image library that has it: Wikimedia Commons or Openverse"""

    image: str
    """Its id in that library: a Commons file's title, such as File:Tcp-handshake.svg,
    or an Openverse id"""

    title: str
    """Its title"""

    author: str | None
    """Who made it, as the library names them, none when it names no one"""

    licence: str | None
    """Its licence, such as CC BY-SA 3.0, none when the library names none"""

    page_url: str
    """The page that describes it, which its Source line links"""

    file_url: str
    """Where its file is"""

    media_type: str | None
    """Its file's media type, such as image/gif, none when the library doesn't say"""

    @field_validator("title")
    @classmethod
    def _one_line_title(cls, title: str) -> str:
        """The title on one line, as its Source line shows it"""
        return flat(title)

    @field_validator("author", "licence")
    @classmethod
    def _one_line_name(cls, named: str | None) -> str | None:
        """What the library named on one line, as its Source line shows it, none
        when it is blank"""
        return None if named is None else flat(named) or None


class Freshness(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    changed_to: Snapshot | None
    """The text the source has now, none when it is the newest version's or the server
    said the file is as it last sent it"""

    etag: str | None = None
    """The ETag the server sent, none when it sent none or wasn't asked"""

    last_modified: str | None = None
    """The Last-Modified the server sent, none when it sent none or wasn't asked"""
