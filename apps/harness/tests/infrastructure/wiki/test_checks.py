import asyncio
import os
import subprocess
import threading
from collections.abc import Mapping
from functools import partial
from pathlib import Path

import pytest

from src.core.config import MathsSettings
from src.infrastructure.wiki import (
    PagesFailedChecks,
    open_checkout,
    page_checks,
    save_checkout,
)
from src.infrastructure.wiki.checks import links_work
from tests.infrastructure.wiki.test_repo import (
    _access,
    _no_redo,
    _remote,
    _settings,
    _show,
)

CHECKS = page_checks(MathsSettings())


def _broken(links: str) -> str:
    return (
        f"it links to pages that don't exist: {links}. Link a page by its path from "
        "the wiki's root, such as [[k8s/pods]], or by its file name, such as "
        "[[pods]], with .md optional and the extension written for any other file, "
        "or write the page"
    )


def _wiki(root: Path, page: str) -> Path:
    for name in (
        "k8s/Pods.md",
        "k8s/nodes.md",
        "media/Figure 1.png",
        "Kamal.md",
        "caf\u00e9.md",
        "cafe\u0301 2.md",
        ".obsidian/workspace.md",
        ".hidden.md",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("# Page\n")
    (root / "notes.md").write_text(page)
    return root


@pytest.mark.parametrize(
    "link",
    [
        "[[k8s/pods]]",
        "[[K8S/PODS.MD]]",
        "[[pods]]",
        "[[Nodes.md]]",
        "[[kamal|Kamal, the deploy tool]]",
        "[[k8s/pods#Scheduling]]",
        "[[k8s/pods#Scheduling#Affinity]]",
        "[[k8s/pods#^b1]]",
        "![[Figure 1.png]]",
        "![[media/figure 1.png|300]]",
        "[[#Heading on this page]]",
        "[[ kamal ]]",
        "| [[pods\\|Pods]] | a |\n| --- | --- |",
        "`[[missing]]`",
        "```\n[[missing]]\n```",
        "    [[missing]]",
        "<div>\n[[missing]]\n</div>",
        "\\[\\[missing]]",
        "[[missing\nacross lines]]",
        "[[pods|*Pods*, `kubectl get pods`]]",
        "%% [[missing]] %%",
        "Kept %%a [[missing]]\n\n[[missing]]%% here",
        "$[[missing]]$",
        "$$\n[[missing]]\n$$",
        "[[cafe\u0301]], [[Caf\u00e9.md]] and [[caf\u00e9 2]]",
    ],
)
def test_a_link_obsidian_resolves_or_that_is_no_link_passes(tmp_path: Path, link: str):
    root = _wiki(tmp_path, f"# Notes\n\n{link}\n")

    assert links_work(root, {"notes.md": ""}, ()) == {}


@pytest.mark.parametrize(
    ("link", "missing"),
    [
        ("[[k8s/missing]]", "[[k8s/missing]]"),
        ("[[pods/k8s]]", "[[pods/k8s]]"),
        ("[[nodes.md.md]]", "[[nodes.md.md]]"),
        ("[[Figure 1]]", "[[figure 1]]"),
        ("[[Pods.png]]", "[[pods.png]]"),
        ("[[pods/]]", "[[pods/]]"),
        ("[[s/pods]]", "[[s/pods]]"),
        ("[[k8s]]", "[[k8s]]"),
        ("[[workspace]]", "[[workspace]]"),
        ("[[.obsidian/workspace]]", "[[.obsidian/workspace]]"),
        ("[[hidden]]", "[[hidden]]"),
        ("[[Missing|Pods]]", "[[missing]]"),
        ("[[missing#Pods]]", "[[missing]]"),
        ("![[missing.png]]", "[[missing.png]]"),
        ("| [[missing\\|m]] | a |\n| --- | --- |", "[[missing]]"),
        ("**[[missing]]**", "[[missing]]"),
        ("[up: [[missing]]](https://e.org)", "[[missing]]"),
        ("%% unclosed [[missing]]", "[[missing]]"),
        ("`%%` [[missing]] `%%`", "[[missing]]"),
        ("$ [[missing]] $", "[[missing]]"),
        ("$a\n[[missing]] b$", "[[missing]]"),
        ("$a$ $b\n[[missing]]$ $c$", "[[missing]]"),
    ],
)
def test_a_link_to_a_file_that_doesnt_exist_fails(
    tmp_path: Path, link: str, missing: str
):
    root = _wiki(tmp_path, f"# Notes\n\n{link}\n")

    assert links_work(root, {"notes.md": ""}, ()) == {"notes.md": [_broken(missing)]}


def test_a_link_to_a_symlink_to_nothing_fails(tmp_path: Path):
    root = _wiki(tmp_path, "# Notes\n\n[[alias]] and [[kamal]]\n")
    (root / "alias.md").symlink_to(root / "nowhere.md")
    (root / "Kamal.md").unlink()
    (root / "Kamal.md").symlink_to(root / "k8s/Pods.md")

    assert links_work(root, {"notes.md": ""}, ()) == {
        "notes.md": [_broken("[[alias]]")]
    }


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        ("[[*nope*]]", "[[*nope*]]"),
        ("[[no\\_such]]", "[[no\\_such]]"),
        ("[[a&amp;b]]", "[[a&amp;b]]"),
        ("[[pods&#124;Pods]]", "[[pods&#124;Pods]]"),
        ("[[k8s/`pods`]]", "[[k8s/`pods`]]"),
        ("[[<b>pods</b>]]", "[[<b>pods</b>]]"),
        ("[[**Pods**#Scheduling|Pods]]", "[[**Pods**]]"),
    ],
)
def test_a_link_whose_target_isnt_plain_text_fails(
    tmp_path: Path, link: str, shown: str
):
    root = _wiki(tmp_path, f"# Notes\n\n{link} and {link}\n")

    assert links_work(root, {"notes.md": ""}, ()) == {
        "notes.md": [
            (
                f"it has links whose target isn't plain text: {shown}. Write a link's "
                "target as plain text, without emphasis, escapes, entities, code or HTML"
            )
        ]
    }
    assert links_work(root, {"notes.md": f"{link}\n\n{link}"}, ()) == {}


def test_only_links_the_page_as_last_fetched_lacks_fail(tmp_path: Path):
    fetched = "# Notes\n\nThe user's [[Someday]] and [[someday#later]].\n"
    root = _wiki(
        tmp_path,
        f"{fetched}\nA third [[someday]], [[Later]] and [[pods]].\n",
    )

    assert links_work(root, {"notes.md": fetched}, ()) == {
        "notes.md": [_broken("[[later]], [[someday]]")]
    }
    assert links_work(root, {"notes.md": (root / "notes.md").read_text()}, ()) == {}


def test_a_page_whose_bytes_arent_utf8_is_checked(tmp_path: Path):
    root = _wiki(tmp_path, "")
    (root / "notes.md").write_bytes(b"caf\xe9 [[missing]] [[pods]]\n")

    assert links_work(root, {"notes.md": "caf\udce9 [[pods]]\n"}, ())["notes.md"][
        0
    ].startswith("it links to pages that don't exist: [[missing]].")


async def test_a_save_refuses_a_page_only_for_the_broken_links_the_run_adds(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    fetched = "# Kamal\n\nLike [[someday]], which isn't written yet.\n"
    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "kamal.md").write_text(fetched)
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "kamal.md").write_text(f"{fetched}\nSee [[argocd]].\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(
                checkout, settings, _access(remote), _no_redo, CHECKS, "edits"
            )
        (checkout.path / "argocd.md").write_text("# ArgoCD\n")
        await save_checkout(
            checkout, settings, _access(remote), _no_redo, CHECKS, "edits"
        )

    assert str(failed.value).startswith(
        "kamal.md: it links to pages that don't exist: [[argocd]]."
    )
    assert _show(remote, "show", "main:kamal.md") == f"{fetched}\nSee [[argocd]].\n"


async def test_a_source_snapshot_is_saved_whatever_links_its_text_holds(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    snapshot = "---\nid: src_000000000000\n---\n\n[1] See [[missing]].\n"
    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "sources").mkdir()
        (checkout.path / "sources" / "src_000000000000.md").write_text(snapshot)
        await save_checkout(
            checkout, settings, _access(remote), _no_redo, CHECKS, "read"
        )

    assert _show(remote, "show", "main:sources/src_000000000000.md") == snapshot


async def test_a_run_may_delete_or_move_a_page_only_once_no_link_to_it_breaks(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    async with open_checkout(settings, _access(remote)) as checkout:
        for page, text in {
            "argocd.md": "# ArgoCD\n",
            "k8s/pods.md": "# Pods\n",
            "kamal.md": "Like [[argocd]], on [[k8s/pods]] and [[pods]].\n",
        }.items():
            (checkout.path / page).parent.mkdir(exist_ok=True)
            (checkout.path / page).write_text(text)
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "argocd.md").unlink()
        (checkout.path / "apps").mkdir()
        (checkout.path / "k8s/pods.md").rename(checkout.path / "apps/pods.md")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(
                checkout, settings, _access(remote), _no_redo, CHECKS, "move"
            )
        (checkout.path / "kamal.md").write_text("Like ArgoCD, on [[apps/pods]].\n")
        await save_checkout(
            checkout, settings, _access(remote), _no_redo, CHECKS, "move"
        )

    assert str(failed.value) == (
        "kamal.md: it links to pages the run deletes or moves: [[argocd]], "
        "[[k8s/pods]]. Keep each page where it was, or change the links to it"
    )
    assert _show(remote, "ls-tree", "-r", "--name-only", "main").split() == [
        ".gitattributes",
        "apps/pods.md",
        "kamal.md",
    ]


async def test_a_moved_page_keeps_the_links_it_had(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "old").mkdir()
        (checkout.path / "old/kamal.md").write_text("# Kamal\n\nLike [[someday]].\n")
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "new").mkdir()
        (checkout.path / "old/kamal.md").rename(checkout.path / "new/kamal.md")
        await save_checkout(
            checkout, settings, _access(remote), _no_redo, CHECKS, "move"
        )

    assert _show(remote, "ls-tree", "-r", "--name-only", "main").split() == [
        ".gitattributes",
        "new/kamal.md",
    ]


async def test_a_save_that_deletes_a_page_walks_the_wiki_once_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    async with open_checkout(settings, _access(remote)) as checkout:
        for page in range(50):
            (checkout.path / f"page{page}.md").write_text(f"See [[page{page + 1}]].\n")
        (checkout.path / "page50.md").write_text("# Last\n")
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")
    walks: list[str | os.PathLike[str]] = []
    walk = os.walk

    def counted_walk(top: str | os.PathLike[str]):
        walks.append(top)
        return walk(top)

    monkeypatch.setattr(os, "walk", counted_walk)
    checking = threading.Event()
    ticked = threading.Event()

    async def ticker() -> None:
        while not checking.is_set():
            await asyncio.sleep(0.01)
        ticked.set()

    def waits_for_the_ticker(
        root: Path, pages: Mapping[str, str], removed: object
    ) -> dict[str, list[str]]:
        checking.set()
        return {} if ticked.wait(5) else {"*": ["the event loop stood still"]}

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "page50.md").unlink()
        ticking = asyncio.create_task(ticker())
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(
                checkout,
                settings,
                _access(remote),
                _no_redo,
                [*CHECKS, partial(asyncio.to_thread, waits_for_the_ticker)],
                "delete",
            )
        await ticking

    assert failed.value.failures == {
        "page49.md": [
            (
                "it links to pages the run deletes or moves: [[page50]]. Keep each "
                "page where it was, or change the links to it"
            )
        ]
    }
    assert len(walks) == 1


async def test_a_save_that_deletes_a_page_skips_a_submodule_named_like_a_page(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "kamal.md").write_text("Like [[argocd]].\n")
        (checkout.path / "argocd.md").write_text("# ArgoCD\n")
        (checkout.path / "old.md").write_text("# Old\n")
        (checkout.path / "module.md").mkdir()
        await asyncio.to_thread(
            subprocess.run,
            [
                "git",
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{'1' * 40},module.md",
            ],
            cwd=checkout.path,
            check=True,
        )
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "seed")

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / "old.md").unlink()
        await save_checkout(
            checkout, settings, _access(remote), _no_redo, CHECKS, "delete"
        )

    assert _show(remote, "ls-tree", "-r", "--name-only", "main").split() == [
        ".gitattributes",
        "argocd.md",
        "kamal.md",
        "module.md",
    ]


def test_a_link_to_a_file_under_a_symlinked_folder_fails(tmp_path: Path):
    root = _wiki(tmp_path, "# Notes\n\n[[linked/Pods]] and [[nodes]]\n")
    (root / "linked").symlink_to(root / "k8s")

    assert links_work(root, {"notes.md": ""}, ()) == {
        "notes.md": [_broken("[[linked/pods]]")]
    }
