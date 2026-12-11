import hashlib
import re
from functools import cache

import pysbd

_NEWLINE = re.compile(r"\r\n|\r|\n")
"""A line break in a file"""


def flat(text: str) -> str:
    """text on one line, each run of whitespace made one space"""
    return " ".join(text.split())


@cache
def _segmenter() -> pysbd.Segmenter:
    """pySBD's English sentence splitter"""
    return pysbd.Segmenter(language="en", clean=False)


def sentences(text: str) -> list[str]:
    """The sentences of a paragraph, each on one line"""
    return [
        sentence
        for sentence in (flat(part) for part in _segmenter().segment(flat(text)))
        if sentence
    ]


def file_lines(text: str) -> list[str]:
    """The lines of a file as they are, numbered as an editor numbers them"""
    lines = _NEWLINE.split(text)
    return lines[:-1] if len(lines) > 1 and lines[-1] == "" else lines


def snapshot_text(lines: tuple[str, ...]) -> str:
    """The lines joined by newlines, the text a snapshot's hash covers"""
    return "\n".join(lines)


def text_sha256(text: str) -> str:
    """The SHA-256 of a snapshot's text, in hex"""
    return hashlib.sha256(text.encode()).hexdigest()


def source_id(sha256: str) -> str:
    """The id a snapshot with that hash is cited by"""
    return f"src_{sha256[:12]}"
