import asyncio
import base64
import json
import os
import re
import shutil
import signal
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from functools import cache
from pathlib import Path

import structlog
from markdown_it import MarkdownIt

from src.clients.zumi_api import WikiAccess
from src.core.config import WikiSettings
from src.infrastructure.sources import SOURCES
from src.infrastructure.wiki.checks import PageCheck
from src.infrastructure.wiki.errors import PagesFailedChecks, WikiFailed
from src.infrastructure.wiki.types import Checkout, Conflict

Access = Callable[[], Awaitable[WikiAccess]]
"""The run's current token for its user's wiki"""

Redo = Callable[[Conflict], Awaitable[str]]
"""The page with the run's edit redone on its current text, empty to leave a page that
is empty or deleted now as it is"""

_FAILED = "A git command on the wiki failed"
"""Why the wiki failed when git did, without git's output, which names the repo"""

_BLAMED = re.compile(r"([0-9a-f]{40,64}) ([0-9]+) [0-9]+")
"""The line git blame --line-porcelain starts each line's details with: its commit and
its number in the file that commit wrote it in"""

_MARKS = re.compile(r"%%|\$\$|^ {0,3}\[\^[^\]]+\]:")
"""What opens or closes a comment or maths block of Obsidian's, or starts a footnote
definition, which the lines after it can carry on"""


def _env(settings: WikiSettings, token: str | None) -> dict[str, str]:
    """git's environment: only the harness's PATH, HOME, LANG and the variables
    settings.git_env names, no user or system config, the research agent as author and
    committer, Git LFS files left as pointers, links checked out as plain files, and
    token as the HTTP username if given"""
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
) -> tuple[int, str]:
    """git's exit code and output for args in cwd; raises WikiFailed when it times out,
    killing every process it started, or fails while check is set"""
    process = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=cwd,
        env=_env(settings, token),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), settings.git_timeout_s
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
    return process.returncode or 0, stdout.decode(errors="replace")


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


async def _stage(
    settings: WikiSettings, path: Path, stage: int, page: str
) -> str | None:
    """The text of page at stage of a conflicted merge, None when it has none"""
    code, text = await _git(settings, path, "show", f":{stage}:{page}", check=False)
    return text if code == 0 else None


async def _blame(
    settings: WikiSettings, path: Path, page: str, ref: str | None = None
) -> list[tuple[str | None, str]]:
    """Each line of page at ref, or in the working tree, without the carriage return a
    CRLF line ends with, and where it was written when a commit by anyone but the
    research agent, by name and mail as committed, wrote it; a line moved within the
    page or whose whitespace alone changed keeps where it was written, and uncommitted
    lines are the run's"""
    code, blamed = await _git(
        settings,
        path,
        "blame",
        "-w",
        "-M",
        "--line-porcelain",
        *([] if ref is None else [ref]),
        "--",
        page,
        check=False,
    )
    if code:
        return []
    lines: list[tuple[str, str, str]] = []
    commit, number, file = "", "", ""
    for line in blamed.split("\n"):
        if line.startswith("\t"):
            lines.append((commit, f"{commit} {number} {file}", line[1:]))
        elif line.startswith("filename "):
            file = line.removeprefix("filename ")
        elif header := _BLAMED.match(line):
            commit, number = header[1], header[2]
    commits = {commit for commit, _, _ in lines if commit.strip("0")}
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
        (written if commit in users else None, line.removesuffix("\r"))
        for commit, written, line in lines
    ]


async def user_lines(
    settings: WikiSettings, path: Path, page: str, ref: str | None = None
) -> list[tuple[int, str]]:
    """Each line of page at ref, or in the working tree, by its number from 1 and
    without the carriage return a CRLF line ends with, that a commit by anyone but the
    research agent, by name and mail, wrote, a line moved within the page or a change
    of whitespace alone keeping its author; uncommitted lines are the run's"""
    return [
        (number, line)
        for number, (written, line) in enumerate(
            await _blame(settings, path, page, ref), 1
        )
        if written is not None
    ]


async def _last_committed_by_user(
    settings: WikiSettings, path: Path, ref: str, file: str
) -> bool:
    """Whether the last commit at ref that touched file is by anyone but the research
    agent, by name and mail"""
    _, author = await _git(
        settings, path, "log", "-1", "--format=%an%x00%ae", ref, "--", file
    )
    return bool(author) and author.rstrip("\n") != (
        f"{settings.author_name}\0{settings.author_email}"
    )


@cache
def _markdown() -> MarkdownIt:
    """A CommonMark parser with GitHub's tables"""
    return MarkdownIt("commonmark").enable("table")


def _blocks(lines: list[str]) -> list[tuple[tuple[str, ...], int]]:
    """For each of lines, the kinds of the markdown blocks it is in, front matter from
    a first line --- to the next line --- included, from the outermost, and the index of
    the line its innermost block starts on"""
    kinds: list[list[str]] = [[] for _ in lines]
    starts = list(range(len(lines)))
    fences = [index for index, line in enumerate(lines) if line == "---"]
    if fences[:1] == [0] and len(fences) > 1:
        for index in range(fences[1] + 1):
            kinds[index].append("front_matter")
    for token in _markdown().parse("\n".join(lines).replace("\r", " ")):
        if token.map is not None:
            start, end = token.map
            for index in range(start, end):
                kinds[index].append(f"{token.type} {token.tag}")
                starts[index] = start
    return [(tuple(kind), start) for kind, start in zip(kinds, starts, strict=True)]


def _marks(lines: list[str]) -> list[tuple[int, str]]:
    """Each HTML block or tag, %%, $$ and footnote label in lines, in order, with the
    index of the line it, or a tag's paragraph, starts on"""
    return sorted(
        [
            *(
                (index, mark[0])
                for index, line in enumerate(lines)
                for mark in _MARKS.finditer(line)
            ),
            *(
                (token.map[0], html.content)
                for token in _markdown().parse("\n".join(lines).replace("\r", " "))
                if token.map is not None
                for html in [token, *(token.children or ())]
                if html.type in ("html_block", "html_inline")
            ),
        ]
    )


async def _user_lines_failures(
    settings: WikiSettings, path: Path, base: str, page: str
) -> list[str]:
    """Why HEAD's page fails to keep the lines the user wrote in page at base: each
    run of consecutive ones, but runs of blank lines, must stand in it together, as
    written and in order, each line in the same kinds of blocks, and starting its block
    or after the same lines of it, with git still crediting its lines to the user, and
    the same HTML, %%, $$ and footnote labels above each of its lines"""
    blamed = await _blame(settings, path, page, base)
    runs: list[list[int]] = []
    for index, (written, _) in enumerate(blamed):
        if written is None:
            continue
        if runs and runs[-1][-1] == index - 1:
            runs[-1].append(index)
        else:
            runs.append([index])
    if not runs:
        return []
    _, before = await _git(settings, path, "show", f"{base}:{page}")
    code, after = await _git(settings, path, "show", f"HEAD:{page}", check=False)
    old = [line.removesuffix("\r") for line in before.split("\n")]
    new = [line.removesuffix("\r") for line in after.split("\n")] if code == 0 else []
    credited = {written for written, _ in await _blame(settings, path, page, "HEAD")}
    old_blocks, new_blocks = _blocks(old), _blocks(new)
    failures: list[str] = []
    kept: list[tuple[int, int]] = []
    at = 0
    for run in runs:
        if not any(old[index].strip() for index in run):
            continue
        opened = old[old_blocks[run[0]][1] : run[0]]
        found = next(
            (
                start
                for start in range(at, len(new) - len(run) + 1)
                if new[new_blocks[start][1] : start] in ([], opened)
                and all(
                    new[start + offset] == old[index]
                    and new_blocks[start + offset][0] == old_blocks[index][0]
                    for offset, index in enumerate(run)
                )
            ),
            None,
        )
        quoted = json.dumps("\n".join(old[index] for index in run), ensure_ascii=False)
        if found is None:
            failures.append(
                "it changes, splits, moves into another kind of block or drops these "
                "lines the user wrote, which must stay as written, together and in "
                f"order: {quoted}"
            )
            continue
        at = found + len(run)
        kept.extend(
            (index, found + offset)
            for offset, index in enumerate(run)
            if old[index].strip()
        )
        if any(blamed[index][0] not in credited for index in run if old[index].strip()):
            failures.append(
                "git no longer credits these lines the user wrote to the user, since "
                "the edit moves them or moves lines past them; keep your lines on the "
                f"same side of them as before: {quoted}"
            )
    old_marks, new_marks = _marks(old), _marks(new)
    hidden = next(
        (
            old[index]
            for index, moved in kept
            if [mark for start, mark in old_marks if start < index]
            != [mark for start, mark in new_marks if start < moved]
        ),
        None,
    )
    if hidden is not None:
        failures.append(
            "it adds, removes, moves or changes HTML, a %% or $$, or a footnote "
            "definition above this line the user wrote, which could hide it or change "
            "how it shows; keep those above the user's lines as they were: "
            f"{json.dumps(hidden, ensure_ascii=False)}"
        )
    return failures


async def _rebasing(settings: WikiSettings, path: Path) -> bool:
    """Whether a rebase stopped part way in the checkout at path"""
    _, state = await _git(settings, path, "rev-parse", "--git-path", "rebase-merge")
    return (path / state.strip()).exists()


async def _rebase(
    settings: WikiSettings, path: Path, upstream: str, redo: Redo
) -> None:
    """Rebases the run's commits on upstream, redoing each page they conflict on with
    redo"""
    await _git(settings, path, "rebase", "--quiet", upstream, check=False)
    while await _rebasing(settings, path):
        _, conflicted = await _git(
            settings, path, "diff", "--name-only", "-z", "--diff-filter=U"
        )
        if not conflicted:
            await _git(settings, path, "rebase", "--abort")
            raise WikiFailed(_FAILED)
        for page in conflicted.split("\0")[:-1]:
            current = await _stage(settings, path, 2, page)
            text = await redo(
                Conflict(
                    path=page,
                    before=await _stage(settings, path, 1, page) or "",
                    edited=await _stage(settings, path, 3, page) or "",
                    current=current or "",
                )
            )
            if text or current == "":
                (path / page).write_text(text, encoding="utf-8")
                await _git(settings, path, "add", "--", page)
            elif current is None:
                await _git(settings, path, "rm", "--quiet", "--force", "--", page)
            else:
                await _git(settings, path, "rebase", "--abort")
                raise WikiFailed("The merge model emptied a page that isn't empty now")
        unchanged, _ = await _git(
            settings, path, "diff", "--cached", "--quiet", check=False
        )
        await _git(
            settings,
            path,
            "-c",
            "core.editor=true",
            "rebase",
            "--skip" if unchanged == 0 else "--continue",
            check=False,
        )


@asynccontextmanager
async def open_checkout(
    settings: WikiSettings, access: Access
) -> AsyncIterator[Checkout]:
    """Clones the user's wiki into a folder of the run's own, removed when it closes; a
    new repo gets a .gitattributes that keeps lfs_patterns in Git LFS"""
    settings.dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=settings.dir))
    checkout = Checkout(path=folder / "wiki", index=folder / "index.sqlite")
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
        else:
            (checkout.path / ".gitattributes").write_text(
                "".join(
                    f"{pattern} filter=lfs diff=lfs merge=lfs -text\n"
                    for pattern in settings.lfs_patterns
                )
            )
        yield checkout
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, True)


async def save_checkout(
    checkout: Checkout,
    settings: WikiSettings,
    access: Access,
    redo: Redo,
    checks: Sequence[PageCheck],
    message: str,
) -> None:
    """Commits the run's edits as the research agent and pushes them, after checking the
    pages they change, that they keep the lines the user wrote and leave the other
    files the user last committed as they are, else uncommitting them; a push rejected
    because other edits landed rebases them on those and tries again. A new wiki's
    .gitattributes alone is no edit"""
    path = checkout.path
    upstream = f"refs/remotes/origin/{settings.branch}"
    await _git(settings, path, "add", "--all")
    changed, _ = await _git(
        settings,
        path,
        "diff",
        "--cached",
        "--quiet",
        "--",
        ".",
        ":(exclude).gitattributes",
        check=False,
    )
    if changed:
        await _git(settings, path, "commit", "--quiet", "--message", message)
    if not await _exists(settings, path, "HEAD"):
        return
    for attempt in range(settings.max_push_attempts):
        if attempt:
            await _rebase(settings, path, upstream, redo)
        base = upstream if await _exists(settings, path, upstream) else None
        if base is not None:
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
            )
        else:
            _, pages = await _git(
                settings, path, "ls-tree", "-r", "--name-only", "-z", "HEAD"
            )
        failures: dict[str, list[str]] = {}
        for page in pages.split("\0")[:-1]:
            if not page.endswith(".md"):
                if (
                    base is not None
                    and page.split("/")[0] != SOURCES
                    and await _last_committed_by_user(settings, path, base, page)
                ):
                    failures[page] = [
                        (
                            "it changes, moves or deletes a file the user last "
                            "committed, which must stay as it is"
                        )
                    ]
                continue
            reasons = [
                *(
                    []
                    if base is None or page.split("/")[0] == SOURCES
                    else await _user_lines_failures(settings, path, base, page)
                ),
                *(
                    reason
                    for check in (checks if (path / page).is_file() else ())
                    for reason in check(path, page)
                ),
            ]
            if reasons:
                failures[page] = reasons
        if failures:
            if base is not None:
                await _git(settings, path, "reset", "--quiet", "--soft", base)
            raise PagesFailedChecks(failures)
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
