from pydantic import BaseModel, ConfigDict

from src.infrastructure.persistence import SourceKind
from src.infrastructure.sources.enums import CheckMethod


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

    extractor: str
    """The libraries and their versions that read the text"""

    title: str | None = None
    """The source's title, when it has one"""

    machine_read: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""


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

    stray_ids: tuple[str, ...]
    """The source ids, and the brackets written like a citation of one, it writes
    outside such a citation, inline code and web addresses"""


class Freshness(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    decided_by: CheckMethod
    """How the check told whether the source changed"""

    changed_to: str | None
    """The id the source's text has now, none when it is the cited snapshot's text"""
