import re
from functools import cache

import pysbd

from src.infrastructure.sources.types import Citation, Claim

_CITED = re.compile(r"\[(src_[0-9a-f]{12}):([0-9]+)(?:-([0-9]+))?\]")
"""A citation of one line, [src_7f3a9c2e81b4:12], or of several, [src_7f3a9c2e81b4:12-14]"""

_BRACKETED = re.compile(r"[\[［]src_[^\]］\n]*[\]］]?", re.IGNORECASE)
"""Anything in brackets, half-width or full-width, that starts like a citation, or
such an opening bracket with the rest of its line when no bracket closes it, so a
line is read once"""

_SOURCE_ID = re.compile(r"\bsrc_[0-9a-f]{12}\b", re.IGNORECASE)
"""A source id"""

_UNCHECKED = re.compile(
    r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)|[A-Za-z][A-Za-z0-9+.-]*(://[^\s\[\]()<>]+)?"
)
"""Inline code, from a run of backticks to the next run of as many, and each run of
the characters a web address's scheme holds with the rest of the address when one
follows, so a long run is read once; an address stops at a bracket, a parenthesis
or an angle bracket"""

_LEADING = re.compile(r"(?:\s*\[src_[^\]\n]*\])+")
"""Citations at the start of a sentence, which belong to the sentence before it"""

_FENCE = re.compile(r"[ \t]*(?:```|~~~)")
"""A line that opens or closes a fenced code block, indented as a list item may
indent it"""


def fenced(text: str) -> list[tuple[int, int]]:
    """Where each fenced code block of text starts and ends"""
    blocks: list[tuple[int, int]] = []
    opened: int | None = None
    start = 0
    for line in text.split("\n"):
        end = start + len(line)
        if _FENCE.match(line):
            if opened is None:
                opened = start
            else:
                blocks.append((opened, end))
                opened = None
        start = end + 1
    if opened is not None:
        blocks.append((opened, len(text)))
    return blocks


def _mentions(text: str) -> list[re.Match[str]]:
    """Each source id of text outside brackets that start like a citation, and
    anything in brackets that starts like one, in order"""
    bracketed = [
        match for match in _BRACKETED.finditer(text) if match[0].endswith(("]", "］"))
    ]
    return sorted(
        [
            *bracketed,
            *(
                match
                for match in _SOURCE_ID.finditer(text)
                if not any(
                    other.start() <= match.start() < other.end() for other in bracketed
                )
            ),
        ],
        key=lambda match: match.start(),
    )


def _unchecked(text: str) -> list[tuple[int, int]]:
    """Where each inline code span and web address of text, where a source id isn't
    a stray and no sentence ends, starts and ends"""
    return [match.span() for match in _UNCHECKED.finditer(text) if match[1] or match[2]]


@cache
def _segmenter() -> pysbd.Segmenter:
    """pySBD's English sentence splitter, giving where each sentence starts and
    ends"""
    return pysbd.Segmenter(language="en", clean=False, char_span=True)


def _sentences(line: str, start: int) -> list[tuple[int, int]]:
    """Where each sentence of a line that starts at start in the answer starts and
    ends, the citations that open a sentence moved to the one before it and a
    sentence starting inside inline code or a web address joined to the one before
    it"""
    unsplit = _unchecked(line)
    spans: list[tuple[int, int]] = []
    for part in _segmenter().segment(line):
        begin = part.start
        if spans and any(first < begin < last for first, last in unsplit):
            spans[-1] = (spans[-1][0], part.end)
            continue
        leading = _LEADING.match(line, begin)
        if spans and leading:
            spans[-1] = (spans[-1][0], leading.end())
            begin = leading.end()
        if line[begin : part.end].strip():
            spans.append((begin, part.end))
    return [(start + begin, start + end) for begin, end in spans]


def _spans(answer: str) -> list[tuple[int, int]]:
    """Where each sentence and each fenced code block of answer starts and ends, a
    line that holds only citations joined to the one before it"""
    spans: list[tuple[int, int]] = []
    fence: int | None = None
    start = 0
    for line in answer.split("\n"):
        end = start + len(line)
        if _FENCE.match(line):
            if fence is None:
                fence = start
            else:
                spans.append((fence, end))
                fence = None
        elif fence is None and spans and _LEADING.fullmatch(line.rstrip()):
            spans[-1] = (spans[-1][0], end)
        elif fence is None and line.strip():
            spans.extend(_sentences(line, start))
        start = end + 1
    if fence is not None:
        spans.append((fence, len(answer)))
    return spans


def claims(answer: str) -> list[Claim]:
    """Each sentence of answer, split by pySBD line by line, and each fenced code
    block, with the citations written in it outside inline code, web addresses and
    fenced code"""
    found = []
    for begin, end in _spans(answer):
        text = answer[begin:end].strip()
        free = [*fenced(text), *_unchecked(text)]
        cited = [
            match
            for match in _CITED.finditer(text)
            if not any(first <= match.start() < last for first, last in free)
        ]
        found.append(
            Claim(
                text=text,
                end=begin + len(answer[begin:end].rstrip()),
                citations=tuple(
                    Citation(
                        source_id=match[1],
                        first=int(match[2]),
                        last=int(match[3] or match[2]),
                        written=match[0],
                    )
                    for match in cited
                ),
                stray_ids=tuple(
                    mention[0]
                    for mention in _mentions(text)
                    if not any(
                        first <= mention.start() < last
                        for first, last in [
                            *free,
                            *(match.span() for match in cited),
                        ]
                    )
                ),
            )
        )
    return found
