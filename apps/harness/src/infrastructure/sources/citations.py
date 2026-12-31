import html
import re
from collections import defaultdict, deque
from functools import cache

import pysbd

from src.infrastructure.sources.schemas import Citation, Claim, ResultCitation

_CITED = re.compile(r"\[(src_[0-9a-f]{12}):([0-9]+)(?:-([0-9]+))?\]")
"""A citation of one line, [src_7f3a9c2e81b4:12], or of several, [src_7f3a9c2e81b4:12-14]"""

_RESULT = re.compile(r"\[run_([0-9]+):([A-Za-z_][A-Za-z0-9_]*)\]")
"""A citation of a metric an experiment run logged, [run_12:accuracy]"""

_BRACKETED = re.compile(r"[\[［](?:src|run)_[^\]］\n]*[\]］]?", re.IGNORECASE)
"""Anything in brackets, half-width or full-width, that starts like a citation of a
source or a result, or such an opening bracket with the rest of its line when no
bracket closes it, so a line is read once"""

_VALUE = re.compile(
    r"(?<![\w.,])(?P<number>[-+\u2212]?(?:\d+(?:\.\d+)?|\.\d+))(?P<percent>[ \t]?%)?"
    r"[ \t]*\Z"
)
"""A number written right before a result citation, signed with +, - or \u2212 or
not, such as 0.93, .93 or 93.1 %, with its percent sign"""

_SOURCE_ID = re.compile(r"\bsrc_[0-9a-f]{12}\b", re.IGNORECASE)
"""A source id"""

_BACKTICKS = re.compile("`+")
"""A run of backticks"""

_UNCHECKED = re.compile(r"\\[\\`]|`+|[A-Za-z][A-Za-z0-9+.-]*(://[^\s\[\]()<>]+)?")
"""A backslash and the backslash or backtick it escapes, a run of backticks, or a run
of the characters a web address's scheme holds with the rest of the address when one
follows; an address stops at a bracket, a parenthesis or an angle bracket"""

_LEADING = re.compile(r"(?:\s*\[(?:src|run)_[^\]\n]*\])+")
"""Citations at the start of a sentence, which belong to the sentence before it"""

_DIRECTION = re.compile(
    r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]|&(?:lrm|rlm);"
    r"|&#(?:[xX](?=[0-9a-fA-F]{1,6};)0*(?:61[cC]|200[eEfF]|202[a-eA-E]|206[6-9])"
    r"|(?=[0-9]{1,7};)0*(?:1564|820[67]|823[4-8]|829[4-7]));"
)
"""A bidirectional control, as a character or as a character reference that markdown
shows as one"""

_FENCE = re.compile(r"[ \t]*(?:`{3,}|~{3,})")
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


def open_fence(text: str) -> str:
    """The fence, as indented, that opens the fenced code block text ends inside, empty
    when it ends outside one"""
    opened = ""
    for line in text.split("\n"):
        if fence := _FENCE.match(line):
            opened = "" if opened else fence[0]
    return opened


def _unchecked(text: str) -> list[tuple[int, int]]:
    """Where each inline code span and web address of text, where a source id isn't
    a stray and no sentence ends, starts and ends; inline code runs from a run of
    backticks no backslash escapes to the next run of as many on its line, found from
    a queue of the runs of each length, so each run is read once"""
    runs: defaultdict[int, deque[int]] = defaultdict(deque)
    for run in _BACKTICKS.finditer(text):
        runs[len(run[0])].append(run.start())
    spans: list[tuple[int, int]] = []
    line_end = -1
    at = 0
    while found := _UNCHECKED.search(text, at):
        at = found.end()
        if found[1]:
            spans.append(found.span())
        elif found[0][0] == "`":
            later = runs[len(found[0])]
            while later and later[0] < at:
                later.popleft()
            if line_end < at:
                newline = text.find("\n", at)
                line_end = len(text) if newline < 0 else newline
            if later and later[0] < line_end:
                at = later.popleft() + len(found[0])
                spans.append((found.start(), at))
    return spans


def controls(text: str) -> list[tuple[int, int, str]]:
    """Where each bidirectional control of text starts and ends, with its code point
    written as visible text, such as U+202E"""
    return [
        (match.start(), match.end(), f"U+{ord(html.unescape(match[0])):04X}")
        for match in _DIRECTION.finditer(text)
    ]


def _free(text: str) -> list[tuple[int, int]]:
    """Where text's fenced code, inline code and web addresses start and end"""
    return [*fenced(text), *_unchecked(text)]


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
    fenced code, the number written right before each result citation and the
    bidirectional controls written from the end of the claim before it, or the answer's
    start, to its end, or the answer's end for the last"""
    found = []
    spans = _spans(answer)
    controls = [
        (match.start(), f"U+{ord(match[0]):04X}" if len(match[0]) == 1 else match[0])
        for match in _DIRECTION.finditer(answer)
    ]
    after = 0
    for index, (begin, end) in enumerate(spans):
        upto = len(answer) if index == len(spans) - 1 else end
        text = answer[begin:end].strip()
        free = _free(text)
        cited = [
            match
            for match in _CITED.finditer(text)
            if not any(first <= match.start() < last for first, last in free)
        ]
        bracketed = [
            match
            for match in _BRACKETED.finditer(text)
            if match[0].endswith(("]", "］"))
        ]
        results = [
            match
            for match in _RESULT.finditer(text)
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
                results=tuple(
                    ResultCitation(
                        run=int(match[1]),
                        metric=match[2],
                        written=match[0],
                        value=None
                        if (
                            value := _VALUE.search(
                                text,
                                max(
                                    (
                                        other.end()
                                        for other in [*cited, *results]
                                        if other.end() <= match.start()
                                    ),
                                    default=0,
                                ),
                                match.start(),
                            )
                        )
                        is None
                        else value[0].strip(),
                    )
                    for match in results
                ),
                stray_ids=tuple(
                    mention[0]
                    for mention in sorted(
                        [
                            *bracketed,
                            *(
                                match
                                for match in _SOURCE_ID.finditer(text)
                                if not any(
                                    other.start() <= match.start() < other.end()
                                    for other in bracketed
                                )
                            ),
                        ],
                        key=lambda match: match.start(),
                    )
                    if not any(
                        first <= mention.start() < last
                        for first, last in [
                            *free,
                            *(match.span() for match in [*cited, *results]),
                        ]
                    )
                ),
                direction_controls=tuple(
                    control for at, control in controls if after <= at < upto
                ),
            )
        )
        after = upto
    return found
