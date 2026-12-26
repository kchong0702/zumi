import asyncio
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping
from functools import cache, partial
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.dollarmath.index import math_inline_dollar

from src.core.config import MathsSettings
from src.infrastructure.maths import MathJaxTimedOut, mathjax_errors

PageCheck = Callable[
    [Path, Mapping[str, str], Collection[str]], Awaitable[dict[str, list[str]]]
]
"""Checks pages, given the wiki's root, each page's path from it with its text as last
fetched, empty when it is new, and the paths from the root of the files the run deleted
or moved away, and returns why each page that fails does"""

_WIKILINK = re.compile(r"\[\[([^\[\]\n]+)\]\]")
"""An Obsidian wikilink or embed, [[target]], [[target|text]] or ![[target]], on one
line"""

_COMMENT = re.compile(r"%%.*?%%", re.DOTALL)
"""An Obsidian comment, %%text%%, across lines and blocks"""


_MATHS = math_inline_dollar(allow_space=False, allow_digits=False)
"""dollarmath's $x$ rule, with no space just inside either $, no digit just before the
opening one and none just after the closing one"""


def _maths_on_one_line(state: StateInline, silent: bool) -> bool:
    """dollarmath's $x$ rule for maths that doesn't cross a line break"""
    start = state.pos
    found = _MATHS(state, True)
    end, state.pos = state.pos, start
    return found and "\n" not in state.src[start:end] and _MATHS(state, silent)


@cache
def _markdown() -> MarkdownIt:
    """A CommonMark parser with GitHub's tables and maths, $x$ on one line and $$
    blocks, that keeps escaped characters apart"""
    markdown = (
        MarkdownIt("commonmark")
        .enable("table")
        .disable("text_join")
        .use(dollarmath_plugin, allow_labels=False, allow_blank_lines=False)
    )
    markdown.inline.ruler.at("math_inline", _maths_on_one_line)
    return markdown


def _targets(text: str) -> Counter[str]:
    """How often text's wikilinks outside code, maths, HTML and comments name each page,
    by its path or file name in lower case and NFC, without the heading or block after
    #; empty for the page itself, and a target holding anything but plain text as
    written, in brackets"""
    prose = ""
    written: dict[int, str] = {}
    for token in _markdown().parse(text):
        if token.type != "inline":
            continue
        for child in token.children or ():
            if child.type == "text" or (
                child.type == "text_special"
                and child.info == "escape"
                and child.content == "|"
            ):
                prose += child.content
            elif child.type in ("softbreak", "hardbreak"):
                prose += "\n"
            else:
                written[len(prose)] = (
                    child.markup
                    if child.type == "text_special" or not child.content
                    else child.markup + child.content + child.markup
                )
                prose += "\0"
        prose += "\n"
    prose = _COMMENT.sub(lambda comment: "\n" * len(comment[0]), prose)
    found: Counter[str] = Counter()
    for link in _WIKILINK.finditer(prose):
        target = link[1].split("|", 1)[0].split("#", 1)[0]
        found[
            unicodedata.normalize("NFC", target.strip().lower())
            if "\0" not in target
            else "[["
            + "".join(
                written.get(at, character)
                for at, character in enumerate(target, link.start(1))
            )
            + "]]"
        ] += 1
    return found


def links_work(
    root: Path, pages: Mapping[str, str], removed: Collection[str]
) -> dict[str, list[str]]:
    """Why each of pages adds wikilinks to files that don't exist under root, found by
    path from root or by file name anywhere outside symlinked folders, in any case, with
    .md optional, keeps links that named a file in removed, or adds links whose target
    isn't plain text"""
    found: list[str] = []
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        found += [
            (Path(folder) / name).relative_to(root).as_posix()
            for name in names
            if not name.startswith(".") and (Path(folder) / name).is_file()
        ]
    files, gone = (
        {
            unicodedata.normalize("NFC", path.lower())
            for path in paths
            if not any(part.startswith(".") for part in path.split("/"))
        }
        for paths in (found, removed)
    )
    names, gone_names = (
        {file.rsplit("/", 1)[-1] for file in kept} for kept in (files, gone)
    )
    failures: dict[str, list[str]] = {}
    for page, before in pages.items():
        text = (root / page).read_text(encoding="utf-8", errors="surrogateescape")
        links = _targets(text)
        added = links - _targets(before) if before != text else Counter[str]()
        broken = [
            target
            for target in links
            if target
            and not target.startswith("[[")
            and not {target, f"{target}.md"} & (files if "/" in target else names)
        ]
        missing = sorted(target for target in broken if target in added)
        cut = sorted(
            target
            for target in broken
            if target not in added
            and {target, f"{target}.md"} & (gone if "/" in target else gone_names)
        )
        marked = sorted(target for target in added if target.startswith("[["))
        if reasons := (
            (
                [
                    "it links to pages that don't exist: "
                    + ", ".join(f"[[{target}]]" for target in missing)
                    + ". Link a page by its path from the wiki's root, such as "
                    "[[k8s/pods]], or by its file name, such as [[pods]], with .md "
                    "optional and the extension written for any other file, or write "
                    "the page"
                ]
                if missing
                else []
            )
            + (
                [
                    "it links to pages the run deletes or moves: "
                    + ", ".join(f"[[{target}]]" for target in cut)
                    + ". Keep each page where it was, or change the links to it"
                ]
                if cut
                else []
            )
            + (
                [
                    "it has links whose target isn't plain text: "
                    + ", ".join(marked)
                    + ". Write a link's target as plain text, without emphasis, "
                    "escapes, entities, code or HTML"
                ]
                if marked
                else []
            )
        ):
            failures[page] = reasons
    return failures


def _maths(text: str) -> Counter[tuple[str, bool]]:
    """How often text's maths outside code holds each LaTeX, with whether it shows as a
    block"""
    found: Counter[tuple[str, bool]] = Counter()
    for token in _markdown().parse(text):
        if token.type == "math_block":
            found[token.content, True] += 1
        for child in token.children or ():
            if child.type == "math_inline":
                found[child.content, child.markup == "$$"] += 1
    return found


def maths_renders(
    settings: MathsSettings,
    root: Path,
    pages: Mapping[str, str],
    removed: Collection[str],
) -> dict[str, list[str]]:
    """Why each of pages adds maths that MathJax, as Obsidian renders it, can't render,
    with MathJax's reason, reading each byte that isn't UTF-8 as U+FFFD; refuses a page
    that adds more than max_per_page pieces, a piece longer than max_chars, and every
    page's maths when MathJax takes longer than timeout_s, without rendering them"""
    added: dict[str, list[tuple[str, bool]]] = {}
    failures: dict[str, list[str]] = {}
    for page, fetched in pages.items():
        text = (root / page).read_bytes().decode(errors="replace")
        before = fetched.encode(errors="surrogateescape").decode(errors="replace")
        if before == text:
            continue
        found = _maths(text) - _maths(before)
        if found.total() > settings.max_per_page:
            failures[page] = [
                (
                    f"it adds {found.total()} pieces of maths, more than the "
                    f"{settings.max_per_page} a page may add at once; put some on "
                    "another page"
                )
            ]
            continue
        added[page] = []
        for latex, block in found:
            if len(latex) > settings.max_chars:
                mark = "$$" if block else "$"
                failures.setdefault(page, []).append(
                    f"the maths {mark}{latex[:60]}…{mark} is {len(latex)} characters, "
                    f"longer than {settings.max_chars}; split it into shorter pieces"
                )
            else:
                added[page].append((latex, block))
    equations = list(
        dict.fromkeys(maths for found in added.values() for maths in found)
    )
    try:
        errors = dict(
            zip(
                equations,
                mathjax_errors(equations, settings.timeout_s),
                strict=True,
            )
        )
    except MathJaxTimedOut as error:
        for page, found in added.items():
            if found:
                failures.setdefault(page, []).append(
                    f"{error} to render the maths this save adds; use fewer or "
                    "shorter pieces of maths"
                )
        return failures
    for page, found in added.items():
        for latex, block in found:
            if (error := errors[latex, block]) is not None:
                mark = "$$" if block else "$"
                failures.setdefault(page, []).append(
                    f"MathJax can't render {mark}{latex}{mark}: {error}"
                )
    return failures


def page_checks(maths: MathsSettings) -> tuple[PageCheck, ...]:
    """The checks every page a run changed must pass before its edits land"""
    return (
        partial(asyncio.to_thread, links_work),
        partial(asyncio.to_thread, maths_renders, maths),
    )
