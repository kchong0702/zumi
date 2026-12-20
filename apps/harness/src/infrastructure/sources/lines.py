import hashlib
import re
from collections.abc import Sequence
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


def _pieces(text: str, most: int) -> list[str]:
    """text cut at spaces into pieces of at most most characters, or at most most when
    a piece has no space"""
    pieces = []
    while len(text) > most:
        cut = text.rfind(" ", 1, most + 1)
        cut = most if cut < 1 else cut
        pieces.append(text[:cut])
        text = text[cut:].lstrip()
    return [*pieces, text]


def sentences(text: str, split_chars: int) -> list[str]:
    """The sentences of a paragraph, each on one line, the paragraph cut into pieces
    of at most split_chars characters first"""
    return [
        sentence
        for piece in _pieces(flat(text), split_chars)
        for sentence in (flat(part) for part in _segmenter().segment(piece))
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


def page_end(lines: Sequence[str], start: int, most_chars: int) -> int:
    """The last line, counted from 1, of the page that starts at line start: as many
    lines as fit in most_chars characters, at least one"""
    end = start
    shown = len(lines[start - 1])
    while end < len(lines) and shown + len(lines[end]) <= most_chars:
        shown += len(lines[end])
        end += 1
    return end


def line_ranges(lines: Sequence[str], most_chars: int) -> list[tuple[int, int]]:
    """lines cut into pages of at most most_chars characters, each its first and last
    line counted from 1, a line longer than that a page of its own"""
    ranges = []
    start = 1
    while start <= len(lines):
        end = page_end(lines, start, most_chars)
        ranges.append((start, end))
        start = end + 1
    return ranges
