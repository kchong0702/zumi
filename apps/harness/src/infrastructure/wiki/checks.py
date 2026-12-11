import os
import re
from collections import Counter
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path

from markdown_it import MarkdownIt

PageCheck = Callable[[Path, str, str], Sequence[str]]
"""Checks one page, given the wiki's root, the page's path from it and its text as last
fetched, empty when it is new, and returns why it fails, nothing when it passes"""

_WIKILINK = re.compile(r"\[\[([^\[\]\0\n]+)\]\]")
"""An Obsidian wikilink or embed, [[target]], [[target|text]] or ![[target]], on one
line"""


@cache
def _markdown() -> MarkdownIt:
    """A CommonMark parser with GitHub's tables that keeps escaped characters apart"""
    return MarkdownIt("commonmark").enable("table").disable("text_join")


def _targets(text: str) -> Counter[str]:
    """How often text's wikilinks outside code and HTML name each page, by its path or
    file name in lower case, without the heading or block after #; empty for the page
    itself"""
    found: Counter[str] = Counter()
    for token in _markdown().parse(text):
        if token.type != "inline":
            continue
        prose = "".join(
            child.content
            if child.type == "text"
            or (child.type == "text_special" and child.content == "|")
            else "\n"
            if child.type in ("softbreak", "hardbreak")
            else "\0"
            for child in token.children or ()
        )
        found.update(
            link.split("|", 1)[0].split("#", 1)[0].strip().lower()
            for link in _WIKILINK.findall(prose)
        )
    return found


def _files(root: Path) -> set[str]:
    """The path from root of every file under it outside hidden folders, in lower
    case"""
    files = set()
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        files.update(
            (Path(folder) / name).relative_to(root).as_posix().lower()
            for name in names
            if not name.startswith(".")
        )
    return files


def links_work(root: Path, page: str, before: str) -> Sequence[str]:
    """Why page adds wikilinks to files that don't exist under root, found by path
    from root or by file name anywhere, in any case, with .md optional"""
    files = _files(root)
    names = {file.rsplit("/", 1)[-1] for file in files}
    added = _targets(
        (root / page).read_text(encoding="utf-8", errors="surrogateescape")
    ) - _targets(before)
    missing = sorted(
        target
        for target in added
        if target and not {target, f"{target}.md"} & (files if "/" in target else names)
    )
    if not missing:
        return []
    return [
        "it links to pages that don't exist: "
        + ", ".join(f"[[{target}]]" for target in missing)
        + ". Link a page by its path from the wiki's root, such as [[k8s/pods]], or "
        "by its file name, such as [[pods]], with .md optional and the extension "
        "written for any other file, or write the page"
    ]


PAGE_CHECKS: tuple[PageCheck, ...] = (links_work,)
"""The checks every page a run changed must pass before its edits land"""
