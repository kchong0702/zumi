import re
from datetime import timedelta
from functools import partial

from src.features.sources.enums import ResearchSourceCheckStatus
from src.features.sources.models import ResearchSourceCheck
from src.infrastructure.sources.citations import claims
from src.infrastructure.sources.schemas import Freshness

OUTDATED = "[outdated]"
"""What opens the highlight, ==[outdated] …==, code puts on a claim of a page that a
refresh run left citing the old snapshot"""

_LINE_MARKS = re.compile(
    r"(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|[0-9]+[.)][ \t]+)*"
)
"""The heading, quote, list and task marks that open a line"""


def _moved(
    old_lines: list[str], new_id: str, new_lines: list[str], citation: re.Match[str]
) -> str:
    """citation citing the first place new_lines holds its lines of old_lines word for
    word, together and in the same order, else as it is"""
    first = int(citation.group(1))
    last = int(citation.group(2) or first)
    if not 1 <= first <= last <= len(old_lines):
        return citation.group(0)
    cited = old_lines[first - 1 : last]
    start = next(
        (
            index
            for index in range(len(new_lines) - len(cited) + 1)
            if new_lines[index : index + len(cited)] == cited
        ),
        None,
    )
    if start is None:
        return citation.group(0)
    if len(cited) == 1:
        return f"[{new_id}:{start + 1}]"
    return f"[{new_id}:{start + 1}-{start + len(cited)}]"


def moved_citations(
    page: str, old_id: str, old_lines: list[str], new_id: str, new_lines: list[str]
) -> str:
    """page with each citation of old_id whose lines new_lines holds word for word,
    together and in the same order, citing their first such place in new_id"""
    return re.sub(
        rf"\[{old_id}:([0-9]+)(?:-([0-9]+))?\]",
        partial(_moved, old_lines, new_id, new_lines),
        page,
    )


def outdated_claims(page: str, old_ids: list[str]) -> str:
    """page with each claim that cites any of old_ids, after the marks that open its
    line, highlighted as ==[outdated] …==, unless it already is"""
    for claim in reversed(claims(page)):
        start = _LINE_MARKS.match(page, claim.end - len(claim.text)).end()
        if any(
            citation.source_id in old_ids for citation in claim.citations
        ) and not page.startswith(f"=={OUTDATED}", start):
            page = f"{page[:start]}=={OUTDATED} {page[start : claim.end]}=={page[claim.end :]}"
    return page


def record_check(
    last: ResearchSourceCheck,
    snapshot_id: str,
    fresh: Freshness | None,
    max_check_days: int,
) -> None:
    """Puts in last what checking its source, newest at snapshot_id, found: unreadable
    without fresh, else unchanged with its gap doubled up to max_check_days, or changed"""
    if fresh is None:
        last.status = ResearchSourceCheckStatus.unreadable
        return
    if fresh.changed_to is None:
        last.status = ResearchSourceCheckStatus.unchanged
        last.snapshot_id = snapshot_id
        last.check_every = min(last.check_every * 2, timedelta(days=max_check_days))
    else:
        last.status = ResearchSourceCheckStatus.changed
        last.snapshot_id = fresh.changed_to.snapshot_id
    last.etag = fresh.etag
    last.last_modified = fresh.last_modified
