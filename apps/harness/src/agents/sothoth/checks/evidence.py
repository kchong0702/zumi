from collections.abc import Mapping
from typing import Any

EVIDENCE = r"^src_[0-9a-f]{12}:[0-9]+(?:-[0-9]+)?$"
"""Snapshot lines a note rests on: src_<id>:<start>-<end>, or src_<id>:<line>"""


def evidence_span(item: str) -> tuple[str, int, int]:
    """The snapshot id and first and last line of item, src_<id>:<start>-<end> or
    src_<id>:<line>"""
    source_id, numbers = item.split(":")
    first, _, last = numbers.partition("-")
    return source_id, int(first), int(last or first)


def evidence_lines(
    evidence: list[str], snapshots: Mapping[str, list[str]]
) -> dict[tuple[str, int], str] | None:
    """Each line evidence names, by its snapshot id and number, in order and once; none
    when a snapshot isn't in snapshots or a line isn't in its snapshot"""
    lines: dict[tuple[str, int], str] = {}
    for item in evidence:
        source_id, first, last = evidence_span(item)
        snapshot = snapshots.get(source_id)
        if snapshot is None or not 1 <= first <= last <= len(snapshot):
            return None
        for number in range(first, last + 1):
            lines[(source_id, number)] = snapshot[number - 1]
    return lines


def returned_lines(state: Mapping[str, Any]) -> set[tuple[str, int]] | None:
    """The snapshot lines deep research's researchers returned, by snapshot id and
    number; none outside deep research"""
    if not state.get("deep_research") or state.get("research_plan") is None:
        return None
    return {
        (source_id, number)
        for source_id, first, last in map(evidence_span, state.get("found_lines", []))
        for number in range(first, last + 1)
    }
