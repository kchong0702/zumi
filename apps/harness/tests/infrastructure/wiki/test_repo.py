import asyncio
import os
import shutil
import socket
import subprocess
from collections.abc import Collection, Mapping
from functools import partial
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from src.clients.zumi_api import WikiAccess
from src.core.config import WikiSettings
from src.infrastructure.wiki import (
    Conflict,
    PagesFailedChecks,
    WikiFailed,
    open_checkout,
    save_checkout,
    written_pages,
)

SEED = "# Pods\n\nline 1\n\nline 2\n\nline 3\n\nline 4\n\nline 5\n"


def _remote(tmp_path: Path) -> Path:
    """An empty bare repo standing in for the user's wiki repo"""
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--quiet", "--bare", "--initial-branch=main", str(remote)],
        check=True,
    )
    return remote


def _settings(tmp_path: Path) -> WikiSettings:
    return WikiSettings(dir=tmp_path / "runs")


def _access(remote: Path):
    async def access() -> WikiAccess:
        return WikiAccess(repoUrl=str(remote), accessToken="unused", expiresIn=3600)

    return access


async def _no_redo(conflict: Conflict) -> str:
    raise AssertionError(f"{conflict.path} was redone")


def _show(remote: Path, *args: str) -> str:
    return subprocess.run(
        ["git", f"--git-dir={remote}", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


async def _seed(remote: Path, settings: WikiSettings) -> None:
    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "k8s").mkdir()
        (checkout.path / "k8s/pods.md").write_text(SEED)
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")


async def test_a_new_wiki_keeps_media_in_lfs_and_every_commit_is_the_research_agents(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)

    await _seed(remote, settings)

    assert _show(remote, "show", "main:.gitattributes").splitlines() == [
        f"{pattern} filter=lfs diff=lfs merge=lfs -text"
        for pattern in settings.lfs_patterns
    ]
    assert _show(remote, "log", "-1", "--format=%an <%ae>|%cn <%ce>") == (
        "Research agent <research-agent@zumi.invalid>|"
        "Research agent <research-agent@zumi.invalid>\n"
    )
    assert _show(remote, "show", "main:k8s/pods.md") == SEED


async def test_a_run_that_edits_nothing_pushes_nothing(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, _access(remote)) as checkout:
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "none")

    assert _show(remote, "rev-parse", "main") == head


async def test_a_run_that_edits_nothing_in_a_new_wiki_pushes_nothing(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)

    async with open_checkout(settings, _access(remote)) as checkout:
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "none")

    assert _show(remote, "branch", "--list") == ""


@pytest.mark.parametrize("seeded", [True, False])
async def test_the_pages_a_run_wrote_count_saved_or_not_and_not_deleted_ones(
    tmp_path: Path, seeded: bool
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    if seeded:
        await _seed(remote, settings)

    async with open_checkout(settings, _access(remote)) as checkout:
        before = await written_pages(checkout, settings)
        (checkout.path / "k8s").mkdir(exist_ok=True)
        (checkout.path / "k8s/pods.md").write_text("# Pods\n")
        (checkout.path / "k8s/nodes.md").write_text("# Nodes\n")
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "a")
        (checkout.path / "k8s/nodes.md").unlink()
        (checkout.path / "k8s/jobs.md").write_text("# Jobs\n")
        after = await written_pages(checkout, settings)

    assert before == (frozenset() if seeded else frozenset({".gitattributes"}))
    assert after - {".gitattributes"} == {"k8s/pods.md", "k8s/jobs.md"}


async def test_two_runs_editing_different_lines_of_one_page_both_land(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text(SEED.replace("line 1", "first run"))
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 5", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        await save_checkout(second, settings, access, _no_redo, (), "second")

    assert _show(remote, "show", "main:k8s/pods.md") == SEED.replace(
        "line 1", "first run"
    ).replace("line 5", "second run")
    assert _show(remote, "log", "--format=%s", "main").split() == [
        "second",
        "first",
        "seed",
    ]


async def test_a_same_line_conflict_is_redone_on_the_page_as_it_is_now(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)
    redone: list[Conflict] = []

    async def redo(conflict: Conflict) -> str:
        redone.append(conflict)
        return SEED.replace("line 3", "first run, then second run")

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text(SEED.replace("line 3", "first run"))
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 3", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        await save_checkout(second, settings, access, redo, (), "second")

    assert redone == [
        Conflict(
            path="k8s/pods.md",
            before=SEED,
            edited=SEED.replace("line 3", "second run"),
            current=SEED.replace("line 3", "first run"),
        )
    ]
    assert _show(remote, "show", "main:k8s/pods.md") == SEED.replace(
        "line 3", "first run, then second run"
    )


async def test_a_merge_that_fails_a_check_is_rejected(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async def one_run_per_page(
        root: Path, pages: Mapping[str, str], removed: Collection[str]
    ) -> dict[str, list[str]]:
        return {
            page: ["two runs edited this page"]
            for page in pages
            if "first run" in (text := (root / page).read_text())
            and "second run" in text
        }

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text(SEED.replace("line 1", "first run"))
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 5", "second run"))
        await save_checkout(first, settings, access, _no_redo, [one_run_per_page], "1")
        landed = _show(remote, "rev-parse", "main")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(
                second, settings, access, _no_redo, [one_run_per_page], "2"
            )

    assert failed.value.failures == {"k8s/pods.md": ["two runs edited this page"]}
    assert _show(remote, "rev-parse", "main") == landed


async def test_a_page_failing_a_check_never_lands(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "k8s/nodes.md").write_text("# Nodes\n")
        (checkout.path / "k8s/notes.txt").write_text("not a page\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(
                checkout,
                settings,
                access,
                _no_redo,
                [
                    partial(
                        asyncio.to_thread,
                        lambda root, pages, removed: {
                            page: [f"{page} is new"] for page in pages
                        },
                    )
                ],
                "nodes",
            )

    assert failed.value.failures == {"k8s/nodes.md": ["k8s/nodes.md is new"]}
    assert _show(remote, "rev-parse", "main") == head


async def test_a_run_out_of_push_attempts_gives_up_without_redoing_its_edit(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path).model_copy(update={"max_push_attempts": 1})
    await _seed(remote, settings)
    access = _access(remote)

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text(SEED.replace("line 3", "first run"))
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 3", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        with pytest.raises(WikiFailed):
            await save_checkout(second, settings, access, _no_redo, (), "second")

    assert _show(remote, "show", "main:k8s/pods.md") == SEED.replace(
        "line 3", "first run"
    )


async def test_an_empty_redo_of_a_page_that_exists_now_fails_the_save(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async def empty(conflict: Conflict) -> str:
        return ""

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text(SEED.replace("line 3", "first run"))
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 3", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        landed = _show(remote, "rev-parse", "main")
        with pytest.raises(WikiFailed):
            await save_checkout(second, settings, access, empty, (), "second")

    assert _show(remote, "rev-parse", "main") == landed


async def test_an_empty_redo_of_a_page_deleted_meanwhile_leaves_it_deleted(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async def empty(conflict: Conflict) -> str:
        return ""

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").unlink()
        (first.path / "k8s/nodes.md").write_text("# Nodes\n")
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 3", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        await save_checkout(second, settings, access, empty, (), "second")

    assert _show(remote, "ls-tree", "-r", "--name-only", "main").split() == [
        ".gitattributes",
        "k8s/nodes.md",
    ]


async def test_a_push_the_server_refuses_is_not_retried_and_says_why(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    pushes = tmp_path / "pushes"
    hook = remote / "hooks/pre-receive"
    hook.write_text(f'#!/bin/sh\necho push >> "{pushes}"\nexit 1\n')
    hook.chmod(0o755)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "k8s/nodes.md").write_text("# Nodes\n")
        with capture_logs() as logs, pytest.raises(WikiFailed) as failed:
            await save_checkout(
                checkout, settings, _access(remote), _no_redo, (), "nodes"
            )

    assert str(failed.value) == "The wiki's server refused the run's edits"
    assert pushes.read_text() == "push\n"
    assert any("pre-receive hook declined" in log.get("output", "") for log in logs)
    assert _show(remote, "rev-parse", "main") == head


async def test_a_rebase_git_refuses_to_start_fails_the_save_as_git_failing(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/nodes.md").write_text("# Nodes\n")
        (second.path / "k8s/jobs.md").write_text("# Jobs\n")
        hook = second.path / ".git/hooks/pre-rebase"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        await save_checkout(first, settings, access, _no_redo, (), "first")
        landed = _show(remote, "rev-parse", "main")
        with pytest.raises(WikiFailed) as failed:
            await save_checkout(second, settings, access, _no_redo, (), "second")

    assert str(failed.value) == "A git command on the wiki failed"
    assert _show(remote, "rev-parse", "main") == landed


async def test_an_empty_redo_of_a_page_emptied_meanwhile_keeps_it_empty(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async def empty(conflict: Conflict) -> str:
        return ""

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "k8s/pods.md").write_text("")
        (second.path / "k8s/pods.md").write_text(SEED.replace("line 3", "second run"))
        await save_checkout(first, settings, access, _no_redo, (), "first")
        await save_checkout(second, settings, access, empty, (), "second")

    assert _show(remote, "ls-tree", "-r", "--name-only", "main").split() == [
        ".gitattributes",
        "k8s/pods.md",
    ]
    assert _show(remote, "show", "main:k8s/pods.md") == ""


def _push_link(remote: Path, tmp_path: Path) -> None:
    """Pushes a commit holding k8s/secret.md, a link to a file outside the repo, to
    remote"""
    clone = tmp_path / "user"
    subprocess.run(["git", "clone", "--quiet", str(remote), str(clone)], check=True)
    (clone / "secret.txt").write_text("a secret\n")
    (clone / "k8s/secret.md").symlink_to(clone / "secret.txt")
    for args in (
        ["add", "k8s/secret.md"],
        [
            "-c",
            "user.name=User",
            "-c",
            "user.email=u@zumi.invalid",
            "commit",
            "-qm",
            "l",
        ],
        ["push", "--quiet", "origin", "HEAD:main"],
    ):
        subprocess.run(["git", "-C", str(clone), *args], check=True)


async def test_a_link_in_the_wiki_is_checked_out_as_a_plain_file(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_link(remote, tmp_path)

    async with open_checkout(settings, _access(remote)) as checkout:
        page = checkout.path / "k8s/secret.md"
        linked, text = page.is_symlink(), page.read_text()

    assert not linked
    assert text == str(tmp_path / "user/secret.txt")


async def test_git_never_sees_the_harness_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    remote = _remote(tmp_path)
    seen = tmp_path / "env"
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "git").write_text(
        f'#!/bin/sh\nenv >> "{seen}"\nexec {shutil.which("git")} "$@"\n'
    )
    (wrapper / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-git")

    await _seed(remote, _settings(tmp_path))

    assert "PATH=" in seen.read_text()
    assert "sk-not-for-git" not in seen.read_text()


async def test_git_gets_the_variables_its_settings_name_and_no_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    remote = _remote(tmp_path)
    seen = tmp_path / "env"
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "git").write_text(
        f'#!/bin/sh\nenv >> "{seen}"\nexec {shutil.which("git")} "$@"\n'
    )
    (wrapper / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/zumi/ca.pem")
    monkeypatch.setenv("NO_PROXY", "no-proxy.example")

    await _seed(
        remote,
        _settings(tmp_path).model_copy(update={"git_env": ("SSL_CERT_FILE",)}),
    )

    assert "SSL_CERT_FILE=/etc/zumi/ca.pem" in seen.read_text().splitlines()
    assert "no-proxy.example" not in seen.read_text()


def _running(pattern: str) -> bool:
    return (
        subprocess.run(
            ["pgrep", "-f", pattern], check=False, capture_output=True
        ).returncode
        == 0
    )


async def test_a_git_command_that_times_out_leaves_no_process_behind(tmp_path: Path):
    silent = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{silent.getsockname()[1]}/user/wiki.git"
    settings = _settings(tmp_path).model_copy(update={"git_timeout_s": 1})

    async def access() -> WikiAccess:
        return WikiAccess(repoUrl=url, accessToken="unused", expiresIn=3600)

    with silent, pytest.raises(WikiFailed):
        async with asyncio.timeout(10), open_checkout(settings, access):
            pass
    async with asyncio.timeout(5):
        while _running(url):
            await asyncio.sleep(0.1)


async def test_a_git_command_reaped_before_its_kill_still_reports_its_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    silent = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{silent.getsockname()[1]}/user/wiki.git"
    settings = _settings(tmp_path).model_copy(update={"git_timeout_s": 1})
    killpg = os.killpg

    def reaped_first(group: int, sig: int) -> None:
        killpg(group, sig)
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", reaped_first)

    async def access() -> WikiAccess:
        return WikiAccess(repoUrl=url, accessToken="unused", expiresIn=3600)

    with silent, pytest.raises(WikiFailed):
        async with asyncio.timeout(10), open_checkout(settings, access):
            pass
