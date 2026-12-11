from pydantic import BaseModel, ConfigDict

from src.infrastructure.persistence import SourceKind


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
    """The file as the server sent it"""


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

    canonical_url: str | None = None
    """The address the source names for itself, such as its rel=canonical link"""

    machine_read: tuple[int, ...] = ()
    """The lines, counted from 1, whose maths a model read from the original's
    picture"""
