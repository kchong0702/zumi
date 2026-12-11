import asyncio
import base64
import os
import shutil
import signal
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path, PurePosixPath

import structlog

from src.clients.zumi_api import WikiAccess
from src.core.config import WikiSettings
from src.infrastructure.wiki.checks import PageCheck
from src.infrastructure.wiki.errors import PagesFailedChecks, WikiFailed
from src.infrastructure.wiki.types import Checkout, Conflict, Unsaved

Access = Callable[[], Awaitable[WikiAccess]]
"""The run's current token for its user's wiki"""

Redo = Callable[[Conflict], Awaitable[str]]
"""The page with the run's edit redone on its current text, empty to leave a page that
is empty or deleted now as it is"""

_FAILED = "A git command on the wiki failed"
"""Why the wiki failed when git did, without git's output, which names the repo"""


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
        await asyncio.to_thread(shutil.rmtree, folder, True)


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
    )
    if code > 1:
        raise WikiFailed(_FAILED)
    return Unsaved(reason="ignored", path=page) if code == 0 else None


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


async def save_checkout(
    checkout: Checkout,
    settings: WikiSettings,
    access: Access,
    redo: Redo,
    checks: Sequence[PageCheck],
    message: str,
) -> None:
    """Commits the run's edits as the research agent and pushes them, after checking the
    pages they change; a push rejected because other edits landed rebases them on those
    and tries again. A new wiki's .gitattributes alone is no edit"""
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
        if await _exists(settings, path, upstream):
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
                "-z",
                "--diff-filter=d",
                upstream,
                "HEAD",
            )
        else:
            _, pages = await _git(
                settings, path, "ls-tree", "-r", "--name-only", "-z", "HEAD"
            )
        failures = {
            page: reasons
            for page in pages.split("\0")[:-1]
            if page.endswith(".md")
            and (
                reasons := [reason for check in checks for reason in check(path, page)]
            )
        }
        if failures:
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
