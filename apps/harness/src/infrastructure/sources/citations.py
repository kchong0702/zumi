import html
import re
import unicodedata
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from functools import cache
from itertools import pairwise

import pysbd
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

from src.infrastructure.sources.schemas import Citation, Claim, ResultCitation

_CITED = re.compile(r"\[(src_[0-9a-f]{12}):([0-9]+)(?:-([0-9]+))?\]")
"""A citation of one line, [src_7f3a9c2e81b4:12], or of several, [src_7f3a9c2e81b4:12-14]"""

_RESULT = re.compile(r"\[run_([0-9]+):([A-Za-z_][A-Za-z0-9_]*)\]")
"""A citation of a metric an experiment run logged, [run_12:accuracy]"""

_BRACKETED = re.compile(r"[\[［](?:src|run)_[^\]］\n]*[\]］]?", re.IGNORECASE)
"""Anything in brackets, half-width or full-width, that starts like a citation of a
source or a result, or such an opening bracket with the rest of its line when no
bracket closes it, so a line is read once"""

_NUMBER = re.compile(
    r"(?<![\w.,])(?<![^\W\d_]-)(?:\d{4}-\d{2}-\d{2}|(?P<number>[-+\u2212]?"
    r"(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?))"
    r"(?!\w|[.,]\d)"
)
"""A number as prose writes it, signed with +, - or \u2212 or not, such as 0.93, .93,
\u22122, 1,200 or 3e-4, in the group number; the end of a range such as 0.9-0.95 is a
number of its own, while a date such as 2026-12-01 and the digits after a letter and
a hyphen, such as GPT-4's, are none"""

_SENTENCE_GOES_ON = re.compile(r"[.,;!?]?(?:[ \t\r\n]|\Z)")
"""What may follow a result citation that stands alone in a sentence: a space, a
tab, a line break or the text's end, with at most one of . , ; ! ? before it"""

_CELL_STARTS = re.compile(r"(?<!\\)\|[ \t]+\Z")
"""What a table cell's text holds before a result citation that is all of it: a |
with no backslash before it, which would escape it, then spaces or tabs"""

_CELL_ENDS = re.compile(r"[ \t]+\|")
"""What a table cell's text holds after a result citation that is all of it"""

_LIST_ITEM = re.compile(r"\s*\d+[.)]\s")
"""An ordered list item's number"""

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

_MARK = "\ue000"
"""A private use character that stands in for a result's value while markdown parses
the answer"""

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


def numbers(text: str) -> list[str]:
    """The numbers text writes, as prose writes them"""
    return [match["number"] for match in _NUMBER.finditer(text) if match["number"]]


def decimal(number: str) -> Decimal | None:
    """A number as prose writes it, with its sign, none when it isn't zero and its
    exponent is out of a Decimal's range"""
    text = number.replace(",", "").replace("\u2212", "-")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None if text.lower().partition("e")[0].strip("+-0.") else Decimal(0)


def _free(text: str) -> list[tuple[int, int]]:
    """Where text's fenced code, inline code and web addresses start and end"""
    return [*fenced(text), *_unchecked(text)]


def _alone(text: str, start: int, end: int) -> bool:
    """Whether the result citation text holds from start to end stands alone: right
    after one space after an upper, lower or title case letter, and right before a
    space, a tab, a line break or text's end with at most one of . , ; ! ? between,
    or as all of a table cell's text, with spaces or tabs and a | on each side"""
    return (
        start >= 2
        and unicodedata.category(text[start - 2]) in ("Lu", "Ll", "Lt")
        and text[start - 1] == " "
        and _SENTENCE_GOES_ON.match(text, end) is not None
    ) or (
        _CELL_STARTS.search(text, text.rfind("\n", 0, start) + 1, start) is not None
        and _CELL_ENDS.match(text, end) is not None
    )


def _isolated(value: str) -> str:
    """value inside a left-to-right isolate, so no direction control around it can
    reorder it"""
    return f"\u2066{value}\u2069"


@cache
def _markdown() -> MarkdownIt:
    """markdown-it parsing CommonMark, raw HTML included, with GFM's tables"""
    return MarkdownIt("commonmark").enable("table")


def _plain(text: str, starts: Sequence[int]) -> set[int]:
    """Which of starts, where result citations of text start in order, have the value
    written before them shown by markdown as top-level text of a paragraph or a table
    cell that holds no ~ outside code; none when text holds _MARK, raw HTML or a $
    outside code"""
    marked = text
    for index, start in reversed(list(enumerate(starts))):
        marked = (
            f"{marked[:start]}{_isolated(f'{_MARK}{index}{_MARK}')} {marked[start:]}"
        )
    tokens = _markdown().parse(marked)
    nodes = list(SyntaxTreeNode(tokens).walk())
    if (
        _MARK in text
        or any(node.type in ("html_block", "html_inline") for node in nodes)
        or any(node.type == "text" and "$" in node.content for node in nodes)
    ):
        return set()
    return {
        starts[int(index)]
        for parent, token in pairwise(tokens)
        if token.type == "inline"
        and parent.type in ("paragraph_open", "th_open", "td_open")
        and not any(
            child.type == "text" and "~" in child.content
            for child in token.children or ()
        )
        for child in token.children or ()
        if child.type == "text" and child.level == 0
        for index in re.findall(f"{_MARK}([0-9]+){_MARK}", child.content)
    }


def _standing(text: str) -> dict[int, bool]:
    """Where text starts each result citation outside code and web addresses that
    stands alone, and whether markdown shows the value written before it as plain
    text"""
    free = _free(text)
    alone = [
        match.start()
        for match in _RESULT.finditer(text)
        if not any(first <= match.start() < last for first, last in free)
        and _alone(text, match.start(), match.end())
    ]
    plain = _plain(text, alone)
    return {start: start in plain for start in alone}


def result_values(
    text: str, values: Mapping[int, Mapping[str, str]]
) -> list[tuple[int, str]]:
    """Where text starts each result citation outside code and web addresses that
    stands alone and whose value markdown shows as plain text, with the value values
    gives it inside a left-to-right isolate"""
    standing = _standing(text)
    return [
        (match.start(), _isolated(value))
        for match in _RESULT.finditer(text)
        if standing.get(match.start(), False)
        and (value := values.get(int(match[1]), {}).get(match[2])) is not None
    ]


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
    fenced code, the numbers it writes and the bidirectional controls written from the
    end of the claim before it, or the answer's start, to its end, or the answer's end
    for the last"""
    found = []
    standing = _standing(answer)
    spans = _spans(answer)
    controls = [
        (match.start(), f"U+{ord(match[0]):04X}" if len(match[0]) == 1 else match[0])
        for match in _DIRECTION.finditer(answer)
    ]
    after = 0
    for index, (begin, end) in enumerate(spans):
        upto = len(answer) if index == len(spans) - 1 else end
        text = answer[begin:end].strip()
        offset = begin + len(answer[begin:end]) - len(answer[begin:end].lstrip())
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
        listed = _LIST_ITEM.match(text)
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
                        alone=offset + match.start() in standing,
                        plain=standing.get(offset + match.start(), False),
                    )
                    for match in results
                ),
                numbers=tuple(
                    number["number"]
                    for number in _NUMBER.finditer(text)
                    if number["number"]
                    and not any(
                        first <= number.start() < last
                        for first, last in [
                            *free,
                            *(match.span() for match in [*cited, *results]),
                            *([listed.span()] if listed else []),
                        ]
                    )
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
