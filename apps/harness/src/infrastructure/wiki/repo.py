import asyncio
import base64
import json
import mimetypes
import os
import re
import shutil
import signal
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

import anyio
import structlog
from markdown_it import MarkdownIt

from src.clients.zumi_api import WikiAccess
from src.core.config import WikiSettings
from src.infrastructure.sources import SOURCES, cited, holds_snapshot
from src.infrastructure.wiki.checks import PageCheck
from src.infrastructure.wiki.errors import (
    EditsClashed,
    MediaNotImage,
    MediaTooLarge,
    PagesFailedChecks,
    WikiFailed,
)
from src.infrastructure.wiki.names import escaped
from src.infrastructure.wiki.schemas import Checkout, Unsaved

Access = Callable[[], Awaitable[WikiAccess]]
"""The run's current token for its user's wiki"""

_FAILED = "A git command on the wiki failed"
"""Why the wiki failed when git did, without git's output, which names the repo"""

_NO_LFS = (
    "-c",
    "filter.lfs.process=",
    "-c",
    "filter.lfs.clean=",
    "-c",
    "filter.lfs.required=false",
)
"""git options that turn Git LFS off, so a file the repo keeps out of Git LFS though
.gitattributes puts it there doesn't look changed in the checkout"""

_BLAMED = re.compile(r"([0-9a-f]{40,64}) [0-9]+ [0-9]+")
"""The line git blame --line-porcelain starts each line's details with, its commit
first"""

_MARKS = re.compile(
    r"%%|\$\$|\[\^[^\]]+\]:|(?:^|\s)\^[A-Za-z0-9-]+[ \t]*$|\ufeff", re.MULTILINE
)
"""An Obsidian comment or maths delimiter, footnote definition or block ID, or a byte
order mark, which can hide lines, change how they show or take the user's links"""

_EXPERIMENT_MARKER = re.compile(r"<!-- /?experiment [a-z0-9][a-z0-9-]{0,62} -->\n?")
"""An experiment block's opening or closing marker line, an HTML comment that ends on
its own line and so hides nothing"""

_LINE_END = re.compile(r"(?<=\r)(?!\n)|\r?\n")
"""A line end as Python and markdown read it: a line feed, a CRLF, or, matching empty
after it so that it stays with its line, a carriage return alone"""


def _env(settings: WikiSettings, token: str | None, literal: bool) -> dict[str, str]:
    """git's environment, without the harness's other variables or git config,
    committing as the research agent, sending token as the HTTP username if given and
    taking paths as they are when literal"""
    config = {
        "filter.lfs.clean": "git-lfs clean -- %f",
        "filter.lfs.smudge": "git-lfs smudge --skip -- %f",
        "filter.lfs.process": "git-lfs filter-process --skip",
        "filter.lfs.required": "true",
        "core.symlinks": "false",
        **(
            {
                "http.extraHeader": "Authorization: Basic "
                + base64.b64encode(f"{token}:".encode()).decode()
            }
            if token
            else {}
        ),
    }
    return {
        **{
            name: os.environ[name]
            for name in ("PATH", "HOME", "LANG", *settings.git_env)
            if name in os.environ
        },
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        **({"GIT_LITERAL_PATHSPECS": "1"} if literal else {}),
        "GIT_AUTHOR_NAME": settings.author_name,
        "GIT_AUTHOR_EMAIL": settings.author_email,
        "GIT_COMMITTER_NAME": settings.author_name,
        "GIT_COMMITTER_EMAIL": settings.author_email,
        "GIT_CONFIG_COUNT": str(len(config)),
        **{f"GIT_CONFIG_KEY_{i}": key for i, key in enumerate(config)},
        **{f"GIT_CONFIG_VALUE_{i}": value for i, value in enumerate(config.values())},
    }


async def _git(
    settings: WikiSettings,
    cwd: Path,
    *args: str,
    token: str | None = None,
    check: bool = True,
    names: bool = False,
    stdin: bytes | None = None,
    literal: bool = True,
    output: Path | None = None,
) -> tuple[int, str]:
    """git's exit code and output, as file names if names is set or written to the file
    output instead, for args in cwd fed stdin, with paths taken as they are when literal;
    raises WikiFailed on a timeout, killing its processes, or checked failure"""
    process = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=cwd,
        env=_env(settings, token, literal),
        stdin=None if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(stdin), settings.git_timeout_s
        )
    except TimeoutError:
        structlog.stdlib.get_logger().warning("git timed out", command=args[0])
        raise WikiFailed(_FAILED) from None
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    if check and process.returncode:
        structlog.stdlib.get_logger().warning(
            "git failed", command=args[0], stderr=stderr.decode(errors="replace")
        )
        raise WikiFailed(_FAILED)
    if output is not None:
        output.write_bytes(stdout)
        return process.returncode or 0, ""
    return process.returncode or 0, (
        os.fsdecode(stdout) if names else stdout.decode(errors="replace")
    )


async def _exists(settings: WikiSettings, path: Path, ref: str) -> bool:
    """Whether ref names a commit in the checkout at path"""
    code, _ = await _git(
        settings,
        path,
        "rev-parse",
        "--verify",
        "--quiet",
        f"{ref}^{{commit}}",
        check=False,
    )
    return code == 0


async def last_author(
    settings: WikiSettings, checkout: Checkout, path: str
) -> str | None:
    """The email of the author of the last commit that changed path in the checkout,
    none when no commit did"""
    if not await _exists(settings, checkout.path, "HEAD"):
        return None
    _, email = await _git(
        settings, checkout.path, "log", "-1", "--format=%ae", "HEAD", "--", path
    )
    return email.strip() or None


async def page_before(
    settings: WikiSettings, checkout: Checkout, page: str, added: str
) -> str | None:
    """The text page had just before the commit that first put added in it, followed
    through renames, none when no commit did or the page wasn't there yet"""
    _, found = await _git(
        settings,
        checkout.path,
        "log",
        "--follow",
        f"-S{added}",
        "--format=%H",
        "--name-only",
        "-z",
        "HEAD",
        "--",
        page,
        names=True,
    )
    if not found:
        return None
    commit, path = found.split("\0")[-3:-1]
    code, text = await _git(
        settings,
        checkout.path,
        "show",
        f"{commit}^:{path.removeprefix('\n')}",
        check=False,
    )
    return text if code == 0 else None


async def _stage(
    settings: WikiSettings, path: Path, stage: int, page: str
) -> str | None:
    """The text of page at stage of a conflicted merge, None when it has none"""
    code, text = await _git(settings, path, "show", f":{stage}:{page}", check=False)
    return text if code == 0 else None


def line_of(text: str, at: int) -> int:
    """The number of the line text's character at is on, as user_lines numbers it"""
    return len(_LINE_END.split(text[:at]))


async def user_lines(
    settings: WikiSettings, path: Path, page: str, ref: str | None = None
) -> list[tuple[int, str]]:
    """Each numbered line of page at ref, or in the working tree, that a commit by
    anyone but the research agent wrote; raises WikiFailed if git can't read or blame it"""
    missing, _ = await _git(
        settings, path, "rev-parse", "--verify", "--quiet", ref or "HEAD", check=False
    )
    if missing or (ref is None and not (path / page).is_file()):
        return []
    _, entry = await _git(settings, path, "ls-tree", ref or "HEAD", "--", page)
    if not entry:
        return []
    _, kind = await _git(settings, path, "cat-file", "-t", f"{ref or 'HEAD'}:{page}")
    if kind != "blob\n":
        return []
    _, blamed = await _git(
        settings,
        path,
        "blame",
        "-w",
        "--line-porcelain",
        *([] if ref is None else [ref]),
        "--",
        page,
    )
    lines: list[tuple[str, str]] = []
    commit = ""
    for line in blamed.split("\n"):
        if line.startswith("\t"):
            lines.extend(
                (commit, part) for part in _LINE_END.split(f"{line[1:]}\n")[:-1]
            )
        elif header := _BLAMED.match(line):
            commit = header[1]
    commits = {commit for commit, _ in lines if commit.strip("0")}
    _, authors = (
        await _git(
            settings,
            path,
            "log",
            "--no-walk",
            "--format=%H%x00%an%x00%ae",
            *commits,
        )
        if commits
        else (0, "")
    )
    users = {
        commit
        for commit, author in (line.split("\0", 1) for line in authors.splitlines())
        if author != f"{settings.author_name}\0{settings.author_email}"
    }
    return [
        (number, line.removesuffix("\r"))
        for number, (commit, line) in enumerate(lines, 1)
        if commit in users
    ]


@cache
def _markdown() -> MarkdownIt:
    """A CommonMark parser with GitHub's tables"""
    return MarkdownIt("commonmark").enable("table")


def _units(lines: list[str]) -> list[tuple[str, ...]]:
    """lines split into their front matter, each top-level markdown block or link
    definition without its trailing blank lines, and each other line on its own"""
    fences = [
        index for index, line in enumerate(lines) if line.rstrip(" \t\r") == "---"
    ]
    matter = fences[1] + 1 if fences[:1] == [0] and len(fences) > 1 else 0
    body = [""] * matter + lines[matter:]
    env: dict[str, Any] = {}
    tokens = _markdown().parse("\n".join(body), env)
    spans = [(0, matter)] if matter else []
    for first, last in sorted(
        [
            *(
                token.map
                for token in tokens
                if token.level == 0 and token.map is not None
            ),
            *(
                reference["map"]
                for reference in [
                    *env.get("references", {}).values(),
                    *env.get("duplicate_refs", []),
                ]
            ),
        ]
    ):
        start, end = first, last
        while end > start + 1 and not lines[end - 1].strip(" \t\r"):
            end -= 1
        if spans and start < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    ends = dict(spans)
    units: list[tuple[str, ...]] = []
    index = 0
    while index < len(lines):
        end = ends.get(index, index + 1)
        units.append(tuple(lines[index:end]))
        index = end
    return units


def _marked(unit: tuple[str, ...]) -> bool:
    """Whether unit is front matter or holds HTML but an experiment block's marker
    lines, %%, $$, a footnote or link definition, a Dataview block, a block ID, a byte
    order mark or a carriage return"""
    text = "\n".join(unit)
    env: dict[str, Any] = {}
    tokens = _markdown().parse(text, env)
    return (
        (unit[0].rstrip(" \t") == "---" and len(unit) > 1)
        or "\r" in text
        or bool(_MARKS.search(text))
        or bool(env.get("references"))
        or any(
            html.type == "html_inline"
            or (
                html.type == "html_block"
                and not _EXPERIMENT_MARKER.fullmatch(html.content)
            )
            for token in tokens
            for html in [token, *(token.children or ())]
        )
        or any(
            token.type == "fence"
            and token.info.lower().split()[:1] in (["dataview"], ["dataviewjs"])
            for token in tokens
        )
    )


def _spans(text: str, units: list[tuple[str, ...]]) -> list[str]:
    """The text of each of units, which split text, with the line end after each of its
    lines"""
    lines = iter(
        map(
            "".join,
            zip(_LINE_END.split(text), [*_LINE_END.findall(text), ""], strict=True),
        )
    )
    return ["".join(next(lines) for _ in unit) for unit in units]


async def _check_user_lines(
    settings: WikiSettings, path: Path, base: str, page: str
) -> tuple[list[str], str | None]:
    """Why HEAD's page does more than add allowed blocks to the user's page at base, or
    else HEAD's page with base's units written back; ([], None) when nothing needs either"""
    if not await user_lines(settings, path, page, base):
        return [], None
    _, before = await _git(settings, path, "show", f"{base}:{page}", names=True)
    code, after = await _git(
        settings, path, "show", f"HEAD:{page}", check=False, names=True
    )
    old = _units(_LINE_END.split(before))
    new = _units(_LINE_END.split(after) if code == 0 else [])
    fetched = _spans(before, old)
    added: list[tuple[str, ...]] = []
    split: list[tuple[str, ...]] = []
    kept = 0
    restored = ""
    for unit, span in zip(new, _spans(after, new), strict=True):
        piece = ""
        if kept < len(old) and unit in {
            form
            for lines in (
                old[kept],
                tuple(line.removesuffix("\r") for line in old[kept]),
            )
            for form in (
                lines,
                tuple(os.fsencode(line).decode(errors="replace") for line in lines),
            )
        }:
            piece = fetched[kept]
            kept += 1
        else:
            added.append(unit)
            if kept and any(fetched[kept:]) and not fetched[kept - 1].endswith("\n"):
                split.append(unit)
        if not piece:
            piece = span
            if span and restored and not restored.endswith("\n"):
                restored += "\n"
        restored += piece
    if kept < len(old):
        return [
            "the user wrote lines on this page, so you may only add blocks to it; it "
            "changes, deletes, moves or joins this block of the page as it was, which "
            "must stay as it is, in order: "
            + escaped(
                json.dumps(
                    "\n".join(old[kept]).replace("\r\n", "\r"), ensure_ascii=False
                )
            )
        ], None
    failures = [
        *(
            "the user wrote lines on this page, so a block you add to it may hold no "
            "HTML but an experiment block's marker lines, %%, $$, footnote or link definition, front matter, Dataview block, "
            "block ID, byte order mark or carriage return without a line feed after "
            "it, which could hide the user's lines or take their links: "
            + escaped(
                json.dumps("\n".join(unit).replace("\r\n", "\r"), ensure_ascii=False)
            )
            for unit in added
            if _marked(unit)
        ),
        *(
            "the user wrote lines on this page, so a block you add to it must go at "
            "its start, at its end or after a line feed, and this one goes after a "
            "line of theirs that a carriage return alone ends, which git doesn't "
            "count as a line end; add it at the end of the page instead: "
            + escaped(json.dumps("\n".join(unit), ensure_ascii=False))
            for unit in split
        ),
    ][:1]
    if failures:
        return failures, None
    return [], restored if restored != after else None


async def _rebasing(settings: WikiSettings, path: Path) -> bool:
    """Whether a rebase stopped part way in the checkout at path"""
    _, state = await _git(settings, path, "rev-parse", "--git-path", "rebase-merge")
    return (path / state.strip()).exists()


async def _rebase(settings: WikiSettings, path: Path, upstream: str) -> None:
    """Rebases the run's commits on upstream, keeping of each snapshot both changed the
    version whose lines hash to its id, the current one first, and one deleted now only
    when a page cites it; raises EditsClashed, leaving the checkout on upstream with the
    run's other edits and those pages as upstream has them, when the run and upstream
    changed the same lines of a page"""
    clashed: list[str] = []
    try:
        code, _ = await _git(
            settings, path, *_NO_LFS, "rebase", "--quiet", upstream, check=False
        )
        if code and not await _rebasing(settings, path):
            raise WikiFailed(_FAILED)
        while not clashed and await _rebasing(settings, path):
            _, conflicted = await _git(
                settings,
                path,
                "diff",
                "--name-only",
                "-z",
                "--diff-filter=U",
                names=True,
            )
            if not conflicted:
                raise WikiFailed(_FAILED)
            for page in conflicted.split("\0")[:-1]:
                if page.split("/")[0] != SOURCES:
                    clashed.append(page)
                    continue
                snapshot_id = PurePosixPath(page).stem
                current = await _stage(settings, path, 2, page)
                edited = await _stage(settings, path, 3, page) or ""
                if current is None and snapshot_id not in cited(path, ""):
                    await _git(settings, path, "rm", "--quiet", "--force", "--", page)
                    continue
                text = next(
                    (
                        text
                        for text in (current, edited)
                        if text is not None and holds_snapshot(text, snapshot_id)
                    ),
                    current or edited,
                )
                (path / page).write_text(text, encoding="utf-8")
                await _git(settings, path, "add", "--", page)
            if clashed:
                break
            unchanged, _ = await _git(
                settings, path, "diff", "--cached", "--quiet", check=False
            )
            await _git(
                settings,
                path,
                *_NO_LFS,
                "-c",
                "core.editor=true",
                "rebase",
                "--skip" if unchanged == 0 else "--continue",
                check=False,
            )
    finally:
        if await _rebasing(settings, path):
            await _git(settings, path, *_NO_LFS, "rebase", "--abort")
    if not clashed:
        return
    code, _ = await _git(
        settings,
        path,
        *_NO_LFS,
        "rebase",
        "--quiet",
        "--strategy-option=ours",
        upstream,
        check=False,
    )
    if code:
        if await _rebasing(settings, path):
            await _git(settings, path, *_NO_LFS, "rebase", "--abort")
        raise WikiFailed(_FAILED)
    await _git(
        settings,
        path,
        "checkout",
        upstream,
        "--pathspec-from-file=-",
        "--pathspec-file-nul",
        stdin=b"".join(os.fsencode(page) + b"\0" for page in clashed),
    )
    await _git(settings, path, "reset", "--quiet", "--soft", upstream)
    raise EditsClashed(clashed)


@asynccontextmanager
async def open_checkout(
    settings: WikiSettings, access: Access
) -> AsyncIterator[Checkout]:
    """Clones the user's wiki, byte for byte but for Git LFS, into a folder of the run's
    own removed when it closes, even when cancelled; a new repo gets a .gitattributes
    for lfs_patterns"""
    settings.dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=settings.dir))
    checkout = Checkout(path=folder / "wiki", index=folder / "index.sqlite", base=None)
    upstream = f"refs/remotes/origin/{settings.branch}"
    try:
        granted = await access()
        await _git(
            settings,
            folder,
            "init",
            "--quiet",
            f"--initial-branch={settings.branch}",
            "wiki",
        )
        (checkout.path / ".git/info").mkdir(exist_ok=True)
        (checkout.path / ".git/info/attributes").write_text(
            "* -text -ident -working-tree-encoding\n"
        )
        await _git(settings, checkout.path, "remote", "add", "origin", granted.repo_url)
        await _git(
            settings,
            checkout.path,
            "fetch",
            "--quiet",
            "origin",
            token=granted.access_token,
        )
        if await _exists(settings, checkout.path, upstream):
            await _git(settings, checkout.path, "reset", "--quiet", "--hard", upstream)
            _, base = await _git(settings, checkout.path, "rev-parse", "HEAD")
            checkout = checkout.model_copy(update={"base": base.strip()})
        else:
            (checkout.path / ".gitattributes").write_text(
                "".join(
                    f"{pattern} filter=lfs diff=lfs merge=lfs -text\n"
                    for pattern in settings.lfs_patterns
                )
            )
        yield checkout
    finally:
        with anyio.CancelScope(shield=True):
            await asyncio.to_thread(shutil.rmtree, folder, True)


async def fetch_media(
    checkout: Checkout, settings: WikiSettings, access: Access, page: str
) -> None:
    """Downloads the Git LFS image at page, by its path from the wiki's root, when the
    checkout still holds the pointer HEAD has for it; raises MediaNotImage for any other
    Git LFS file and MediaTooLarge over max_media_bytes"""
    code, _ = await _git(
        settings,
        checkout.path,
        "lfs",
        "pointer",
        "--check",
        f"--file={page}",
        check=False,
    )
    if code:
        return
    code, pointer = await _git(
        settings, checkout.path, "cat-file", "blob", f"HEAD:{page}", check=False
    )
    if code or pointer.encode() != (checkout.path / page).read_bytes():
        return
    if not (
        mimetypes.guess_type("file" + PurePosixPath(page).suffix)[0] or ""
    ).startswith("image/"):
        raise MediaNotImage
    size = int(dict(line.split(" ", 1) for line in pointer.splitlines())["size"])
    if size > settings.max_media_bytes:
        raise MediaTooLarge(page, size, settings.max_media_bytes)
    await _git(
        settings,
        checkout.path,
        "lfs",
        "smudge",
        "--",
        page,
        token=(await access()).access_token,
        stdin=pointer.encode(),
        output=checkout.path / page,
    )


async def unsaved_page(
    checkout: Checkout, settings: WikiSettings, page: str
) -> Unsaved | None:
    """What keeps the run from saving a file at page, by its path from the wiki's
    root: a file of the checkout where one of its folders would be, a folder at page,
    or the wiki's ignore rules; none when nothing does. Raises WikiFailed when git
    fails"""
    for folder in reversed(PurePosixPath(page).parents[:-1]):
        found = checkout.path / folder
        if found.exists() and not found.is_dir():
            return Unsaved(reason="file", path=str(folder))
    if (checkout.path / page).is_dir():
        return Unsaved(reason="folder", path=page)
    code, _ = await _git(
        settings,
        checkout.path,
        "check-ignore",
        "--quiet",
        "--",
        f"./{page}",
        check=False,
        literal=False,
    )
    if code > 1:
        raise WikiFailed(_FAILED)
    return Unsaved(reason="ignored", path=page) if code == 0 else None


async def page_at_start(checkout: Checkout, settings: WikiSettings, page: str) -> str:
    """The text page had when the checkout started, by its path from the wiki's root,
    empty when it wasn't there"""
    if checkout.base is None:
        return ""
    code, text = await _git(
        settings, checkout.path, "show", f"{checkout.base}:{page}", check=False
    )
    return text if code == 0 else ""


async def written_pages(checkout: Checkout, settings: WikiSettings) -> frozenset[str]:
    """The files the run wrote since the checkout started, saved or not, by their paths
    from the wiki's root; those it deleted are left out"""
    _, new = await _git(
        settings,
        checkout.path,
        "ls-files",
        "-z",
        "--others",
        "--exclude-standard",
        *(() if checkout.base else ("--cached",)),
    )
    changed = ""
    if checkout.base is not None:
        _, changed = await _git(
            settings,
            checkout.path,
            "diff",
            "--name-only",
            "-z",
            checkout.base,
        )
    return frozenset(
        page
        for page in (new + changed).split("\0")
        if page and (checkout.path / page).exists()
    )


async def at_upstream(checkout: Checkout, settings: WikiSettings) -> Checkout:
    """checkout starting from its upstream, where a failed save leaves its edits, or
    as it is when the wiki has no upstream yet"""
    code, upstream = await _git(
        settings,
        checkout.path,
        "rev-parse",
        "--verify",
        "--quiet",
        f"refs/remotes/origin/{settings.branch}",
        check=False,
    )
    return checkout if code else checkout.model_copy(update={"base": upstream.strip()})


async def save_checkout(
    checkout: Checkout,
    settings: WikiSettings,
    access: Access,
    checks: Sequence[PageCheck],
    message: str,
    *,
    asked_for: bool = False,
) -> None:
    """Commits the run's edits as the research agent and pushes them once they pass the
    checks and, unless asked_for by the user, keep the user's lines, rebasing as needed"""
    path = checkout.path
    upstream = f"refs/remotes/origin/{settings.branch}"
    await _git(settings, path, "add", "--all")
    if await _exists(settings, path, "HEAD"):
        _, changed = await _git(
            settings, path, "diff-index", "--cached", "-z", "HEAD", names=True
        )
        fields = changed.split("\0")[:-1]
        bases = {
            page: entry.split()[2]
            for entry, page in zip(fields[::2], fields[1::2], strict=True)
            if (path / page).is_file()
        }
        if bases:
            _, blobs = await _git(
                settings,
                path,
                "hash-object",
                "--no-filters",
                "--stdin-paths",
                stdin=b"".join(
                    b'"'
                    + b"".join(
                        bytes([byte])
                        if 32 <= byte < 127 and byte not in b'"\\'
                        else b"\\%03o" % byte
                        for byte in os.fsencode(page)
                    )
                    + b'"\n'
                    for page in bases
                ),
            )
            kept = [
                page
                for page, blob in zip(bases, blobs.split(), strict=True)
                if blob == bases[page]
            ]
            if kept:
                await _git(
                    settings,
                    path,
                    "reset",
                    "--quiet",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                    "HEAD",
                    stdin=b"".join(os.fsencode(page) + b"\0" for page in kept),
                )
    _, staged = await _git(
        settings, path, "diff", "--cached", "--name-only", "-z", names=True
    )
    if set(staged.split("\0")[:-1]) - {".gitattributes"}:
        await _git(settings, path, "commit", "--quiet", "--message", message)
    if not await _exists(settings, path, "HEAD"):
        return
    for attempt in range(settings.max_push_attempts):
        if attempt:
            await _rebase(settings, path, upstream)
        has_upstream = await _exists(settings, path, upstream)
        if has_upstream:
            _, ahead = await _git(
                settings, path, "rev-list", "--count", f"{upstream}..HEAD"
            )
            if ahead.strip() == "0":
                return
            _, pages = await _git(
                settings,
                path,
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                upstream,
                "HEAD",
                names=True,
            )
        else:
            _, pages = await _git(
                settings, path, "ls-tree", "-r", "--name-only", "-z", "HEAD", names=True
            )
        removed: set[str] = set()
        moved: dict[str, str] = {}
        if has_upstream:
            _, gone = await _git(
                settings,
                path,
                "diff",
                "--name-status",
                "--find-renames",
                "--diff-filter=DR",
                "-z",
                upstream,
                "HEAD",
                names=True,
            )
            fields = iter(gone.split("\0")[:-1])
            for status in fields:
                removed.add(old := next(fields))
                if status.startswith("R"):
                    moved[next(fields)] = old
        failures: dict[str, list[str]] = {}
        restored: dict[str, str] = {}
        fetched: dict[str, str] = {}
        for page in pages.split("\0")[:-1]:
            reasons: list[str] = []
            if has_upstream and not asked_for and page.split("/")[0] != SOURCES:
                if page.endswith(".md"):
                    reasons, text = await _check_user_lines(
                        settings, path, upstream, page
                    )
                    if text is not None:
                        restored[page] = text
                else:
                    _, author = await _git(
                        settings,
                        path,
                        "log",
                        "-1",
                        "--format=%an%x00%ae",
                        upstream,
                        "--",
                        page,
                    )
                    if author and author.rstrip("\n") != (
                        f"{settings.author_name}\0{settings.author_email}"
                    ):
                        reasons = [
                            (
                                "it changes, moves or deletes a file the user last "
                                "committed, which must stay as it is"
                            )
                        ]
            if (
                page.endswith(".md")
                and page.split("/")[0] != SOURCES
                and (path / page).is_file()
            ):
                code, before = (
                    await _git(
                        settings,
                        path,
                        "show",
                        f"{upstream}:{moved.get(page, page)}",
                        check=False,
                        names=True,
                    )
                    if has_upstream
                    else (1, "")
                )
                fetched[page] = before if code == 0 else ""
            if reasons:
                failures[page] = reasons
        if removed:
            _, tree = await _git(
                settings, path, "ls-tree", "-r", "--name-only", "-z", "HEAD", names=True
            )
            for page in set(tree.split("\0")[:-1]) - set(pages.split("\0")[:-1]):
                if (
                    page.endswith(".md")
                    and page.split("/")[0] != SOURCES
                    and (path / page).is_file()
                ):
                    fetched[page] = await asyncio.to_thread(
                        (path / page).read_text,
                        encoding="utf-8",
                        errors="surrogateescape",
                    )
        for check in checks:
            for page, reasons in (await check(path, fetched, removed)).items():
                failures[page] = [*failures.get(page, []), *reasons]
        if failures:
            if has_upstream:
                await _git(settings, path, "reset", "--quiet", "--soft", upstream)
            raise PagesFailedChecks(failures)
        for page, text in restored.items():
            (path / page).write_bytes(os.fsencode(text))
            await _git(settings, path, "add", "--", page)
        if restored:
            unchanged, _ = await _git(
                settings, path, "diff", "--cached", "--quiet", upstream, check=False
            )
            if unchanged == 0:
                await _git(settings, path, "reset", "--quiet", "--soft", upstream)
                return
            await _git(settings, path, "commit", "--quiet", "--amend", "--no-edit")
        code, pushed = await _git(
            settings,
            path,
            "push",
            "--porcelain",
            "origin",
            f"HEAD:refs/heads/{settings.branch}",
            token=(await access()).access_token,
            check=False,
        )
        if code == 0:
            return
        if not any(line.startswith("!\t") for line in pushed.splitlines()):
            structlog.stdlib.get_logger().warning("git push failed", output=pushed)
            raise WikiFailed(_FAILED)
        _, landed = await _git(
            settings, path, "rev-parse", "--verify", "--quiet", upstream, check=False
        )
        await _git(
            settings,
            path,
            "fetch",
            "--quiet",
            "origin",
            token=(await access()).access_token,
        )
        _, landing = await _git(
            settings, path, "rev-parse", "--verify", "--quiet", upstream, check=False
        )
        if landing == landed:
            structlog.stdlib.get_logger().warning("git push refused", output=pushed)
            raise WikiFailed("The wiki's server refused the run's edits")
    raise WikiFailed("Other edits to the wiki kept landing first")
