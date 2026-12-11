import re
from collections.abc import Iterable
from pathlib import Path

import yaml

from src.infrastructure.persistence import SourceRead

CITATION = re.compile(r"\bsrc_[0-9a-f]{12}\b")
"""A snapshot's id, as a note or an answer cites it, such as [src_7f3a9c2e81b4:12]"""

SOURCES = "sources"
"""The wiki folder that holds the snapshots"""


def snapshot_path(wiki: Path, source_id: str) -> Path:
    """Where the snapshot source_id lives in the wiki"""
    return wiki / SOURCES / f"{source_id}.md"


def write_snapshot(wiki: Path, read: SourceRead, machine_read: Iterable[int]) -> bool:
    """Writes read's snapshot into the wiki unless one of its text is there, and says
    whether it wrote it"""
    if read.source_id is None or read.text is None:
        return False
    path = snapshot_path(wiki, read.source_id)
    if path.exists():
        return False
    path.parent.mkdir(exist_ok=True)
    front = yaml.safe_dump(
        {
            "id": read.source_id,
            "sha256": read.sha256,
            "kind": str(read.kind),
            "extractor": read.extractor,
            "machine_read": list(machine_read),
        },
        sort_keys=False,
        allow_unicode=True,
    )
    body = "".join(
        f"[{number}] {line}\n"
        for number, line in enumerate(read.text.split("\n"), start=1)
    )
    path.write_text(f"---\n{front}---\n\n{body}", encoding="utf-8")
    return True


def cited(wiki: Path | None, answer: str) -> set[str]:
    """The snapshot ids that answer or any page of the wiki outside its sources folder
    and hidden folders cites"""
    found = set(CITATION.findall(answer))
    if wiki is None:
        return found
    for page in wiki.rglob("*.md"):
        parts = page.relative_to(wiki).parts
        if parts[0] != SOURCES and not any(part.startswith(".") for part in parts):
            found.update(CITATION.findall(page.read_text(errors="replace")))
    return found
