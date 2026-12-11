import hashlib
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath

import structlog

from src.infrastructure.wiki.names import escaped
from src.infrastructure.wiki.types import PageHit

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, sha256 TEXT NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(path UNINDEXED, name, body);
CREATE TABLE IF NOT EXISTS links (
    source TEXT NOT NULL,
    target TEXT NOT NULL COLLATE NOCASE
);
CREATE INDEX IF NOT EXISTS links_by_source ON links (source);
CREATE INDEX IF NOT EXISTS links_by_target ON links (target);
"""
"""The index's tables: each page's hash, its text for full-text search, and its
wikilinks"""

_WIKILINK = re.compile(r"\[\[([^\]|#]+)")
"""The page an Obsidian [[wikilink]] names, before any | alias or # heading"""


def _pages(root: Path) -> dict[str, str]:
    """The text of every markdown page under root outside hidden folders, by its path
    from root, leaving out a page whose path isn't UTF-8, links and anything else that
    isn't a regular file"""
    pages = {}
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in files:
            page = Path(folder) / name
            if (
                name.endswith(".md")
                and not name.startswith(".")
                and page.is_file(follow_symlinks=False)
            ):
                path = page.relative_to(root).as_posix()
                if escaped(path) != path:
                    structlog.stdlib.get_logger().warning(
                        "search_wiki left out a page whose name isn't UTF-8"
                    )
                    continue
                pages[path] = page.read_text(encoding="utf-8", errors="replace")
    return pages


def _forget(db: sqlite3.Connection, path: str) -> None:
    """Removes the page at path from the index"""
    db.execute("DELETE FROM files WHERE path = ?", (path,))
    db.execute("DELETE FROM pages WHERE path = ?", (path,))
    db.execute("DELETE FROM links WHERE source = ?", (path,))


def _sync(db: sqlite3.Connection, root: Path) -> None:
    """Brings the index up to date with the pages under root, reindexing only the
    pages whose text changed"""
    stored = dict(db.execute("SELECT path, sha256 FROM files").fetchall())
    pages = _pages(root)
    for path, text in pages.items():
        digest = hashlib.sha256(text.encode()).hexdigest()
        if stored.get(path) == digest:
            continue
        _forget(db, path)
        db.execute("INSERT INTO files VALUES (?, ?)", (path, digest))
        db.execute(
            "INSERT INTO pages (path, name, body) VALUES (?, ?, ?)",
            (path, PurePosixPath(path).stem, text),
        )
        db.executemany(
            "INSERT INTO links VALUES (?, ?)",
            [(path, target.strip()) for target in _WIKILINK.findall(text)],
        )
    for path in stored.keys() - pages.keys():
        _forget(db, path)


def _search(index: Path, root: Path, match: str, limit: int) -> list[PageHit]:
    """The pages matching the FTS5 query match, best first, after syncing index with
    root in the same transaction"""
    with closing(sqlite3.connect(index, isolation_level=None)) as db:
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        _sync(db, root)
        rows = db.execute(
            "SELECT path, snippet(pages, 2, '[', ']', '…', 16) FROM pages"
            " WHERE pages MATCH ? ORDER BY rank LIMIT ?",
            (match, limit),
        ).fetchall()
        hits = [
            PageHit(
                path=path,
                snippet=snippet,
                links=tuple(
                    target
                    for (target,) in db.execute(
                        "SELECT DISTINCT target FROM links WHERE source = ?"
                        " ORDER BY target",
                        (path,),
                    )
                ),
                linked_from=tuple(
                    source
                    for (source,) in db.execute(
                        "SELECT DISTINCT source FROM links WHERE target IN (?, ?)"
                        " ORDER BY source",
                        (PurePosixPath(path).stem, path.removesuffix(".md")),
                    )
                ),
            )
            for path, snippet in rows
        ]
        db.execute("COMMIT")
    return hits


def search(index: Path, root: Path, query: str, limit: int) -> list[PageHit]:
    """The pages under root holding every word of query, best first, at most limit,
    from index, which is synced with root first and rebuilt when lost or unreadable"""
    words = query.split()
    if not words:
        return []
    match = " ".join('"' + word.replace('"', '""') + '"' for word in words)
    try:
        return _search(index, root, match, limit)
    except sqlite3.DatabaseError:
        index.unlink(missing_ok=True)
        return _search(index, root, match, limit)
