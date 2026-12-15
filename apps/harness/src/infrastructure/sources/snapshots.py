import re
from pathlib import Path

import yaml

from src.infrastructure.persistence import SourceRead
from src.infrastructure.sources.lines import snapshot_text, source_id, text_sha256

CITATION = re.compile(r"\bsrc_[0-9a-f]{12}\b")
"""A snapshot's id, as a note or an answer cites it, such as [src_7f3a9c2e81b4:12]"""

SOURCES = "sources"
"""The wiki folder that holds the snapshots"""


def snapshot_path(wiki: Path, source_id: str) -> Path:
    """Where the snapshot source_id lives in the wiki"""
    return wiki / SOURCES / f"{source_id}.md"


def _numbers(path: Path, body: str) -> bool:
    """Whether the snapshot file at path numbers exactly the lines of body"""
    held = path.read_text(encoding="utf-8", errors="replace")
    return held.startswith("---\n") and held.partition("\n---\n\n")[2] == body


def held_sha256(wiki: Path, snapshot_id: str) -> str | None:
    """The full hash the front matter of the wiki's snapshot snapshot_id names, none
    when the wiki has no such file or its front matter names none"""
    path = snapshot_path(wiki, snapshot_id)
    if not path.exists():
        return None
    held = path.read_text(encoding="utf-8", errors="replace")
    try:
        front = yaml.safe_load(held.partition("\n---\n")[0].removeprefix("---\n"))
    except yaml.YAMLError:
        return None
    sha256 = front.get("sha256") if isinstance(front, dict) else None
    return sha256 if isinstance(sha256, str) else None


def holds_snapshot(page: str, snapshot_id: str) -> bool:
    """Whether page is a snapshot file whose lines, numbered from 1, hash to
    snapshot_id"""
    body = page.partition("\n---\n\n")[2]
    if not page.startswith("---\n") or not body.endswith("\n"):
        return False
    lines = []
    for number, line in enumerate(body.removesuffix("\n").split("\n"), start=1):
        if not line.startswith(f"[{number}] "):
            return False
        lines.append(line.removeprefix(f"[{number}] "))
    return source_id(text_sha256(snapshot_text(tuple(lines)))) == snapshot_id


def write_snapshot(wiki: Path, read: SourceRead) -> bool:
    """Writes read's snapshot into the wiki unless a file numbering its lines is there,
    writing over one that numbers other lines, which the caller checked is not another
    text's, and says whether it made a new file"""
    if read.source_id is None or read.text is None:
        return False
    path = snapshot_path(wiki, read.source_id)
    body = "".join(
        f"[{number}] {line}\n"
        for number, line in enumerate(read.text.split("\n"), start=1)
    )
    existed = path.exists()
    if existed and _numbers(path, body):
        return False
    path.parent.mkdir(exist_ok=True)
    front = yaml.safe_dump(
        {
            "id": read.source_id,
            "sha256": read.sha256,
            "kind": str(read.kind),
            "extractor": read.extractor,
            "machine_read": list(read.machine_read),
        },
        sort_keys=False,
        allow_unicode=True,
    )
    path.write_text(f"---\n{front}---\n\n{body}", encoding="utf-8")
    return not existed


def cited(wiki: Path | None, answer: str, ids: re.Pattern[str] = CITATION) -> set[str]:
    """The snapshot ids, or the other ids matching ids, that answer or any page of the
    wiki outside its sources folder and hidden folders names"""
    found = set(ids.findall(answer))
    if wiki is None:
        return found
    for page in wiki.rglob("*.md"):
        parts = page.relative_to(wiki).parts
        if parts[0] != SOURCES and not any(part.startswith(".") for part in parts):
            found.update(ids.findall(page.read_text(errors="replace")))
    return found
