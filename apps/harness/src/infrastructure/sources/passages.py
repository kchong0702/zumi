import sqlite3
from collections.abc import Sequence
from contextlib import closing

from src.infrastructure.sources.lines import line_ranges


def best_passages(
    lines: Sequence[str], query: str, passage_chars: int, limit: int
) -> list[tuple[int, int]]:
    """At most limit passages of lines, each at most passage_chars characters, as
    first and last lines from 1, best first by FTS5's BM25 for any word of query"""
    words = query.split()
    if not words:
        return []
    ranges = line_ranges(lines, passage_chars)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE passages USING fts5(start UNINDEXED, body)")
        db.executemany(
            "INSERT INTO passages VALUES (?, ?)",
            [(start, "\n".join(lines[start - 1 : end])) for start, end in ranges],
        )
        starts = [
            start
            for (start,) in db.execute(
                "SELECT start FROM passages WHERE passages MATCH ? ORDER BY rank "
                "LIMIT ?",
                (
                    " OR ".join('"' + word.replace('"', '""') + '"' for word in words),
                    limit,
                ),
            )
        ]
    ends = dict(ranges)
    return [(start, ends[start]) for start in starts]
