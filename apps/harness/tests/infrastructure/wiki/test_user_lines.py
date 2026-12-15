import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from deepagents.backends import FilesystemBackend

from src.infrastructure.wiki import (
    Checkout,
    Conflict,
    PagesFailedChecks,
    WikiFailed,
    open_checkout,
    save_checkout,
    user_lines,
)
from tests.infrastructure.wiki.test_repo import (
    SEED,
    _access,
    _no_redo,
    _remote,
    _seed,
    _settings,
    _show,
)

NOTE = "Pods are cheap to start."
ADDED = (
    "the user wrote lines on this page, so you may only add blocks to it; it "
    "changes, deletes, moves or joins this block of the page as it was, which must "
    "stay as it is, in order: "
)
MARKED = (
    "the user wrote lines on this page, so a block you add to it may hold no HTML "
    "but an experiment block's marker lines, %%, $$, footnote or link definition, front matter, Dataview block, block ID, byte "
    "order mark or carriage return without a line feed after it, which could hide the "
    "user's lines or take their links: "
)
SPLIT = (
    "the user wrote lines on this page, so a block you add to it must go at its start, "
    "at its end or after a line feed, and this one goes after a line of theirs that a "
    "carriage return alone ends, which git doesn't count as a line end; add it at the "
    "end of the page instead: "
)


def _push_as_user(
    remote: Path,
    tmp_path: Path,
    edit: Callable[[Path], None],
    email: str = "kelvin@zumi.invalid",
) -> None:
    """Pushes edit of a fresh clone of remote as the user, the way Obsidian's git
    plugin pushes under their own name"""
    clone = tmp_path / f"user-{uuid4().hex[:8]}"
    subprocess.run(["git", "clone", "--quiet", str(remote), str(clone)], check=True)
    edit(clone)
    for args in (
        ["add", "--all"],
        [
            "-c",
            "user.name=Kelvin",
            "-c",
            f"user.email={email}",
            "commit",
            "-qm",
            "my note",
        ],
        ["push", "--quiet", "origin", "HEAD:main"],
    ):
        subprocess.run(["git", "-C", str(clone), *args], check=True)


def _add_note(clone: Path) -> None:
    page = clone / "k8s/pods.md"
    page.write_text(page.read_text().replace("line 2\n", f"line 2\n{NOTE}\n"))


async def test_the_users_line_survives_an_update_untouched(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(
            page.read_text().replace("line 4\n", "line 4\n\nline 4, updated\n")
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "update")

    landed = _show(remote, "show", "main:k8s/pods.md")
    assert landed == SEED.replace("line 2\n", f"line 2\n{NOTE}\n").replace(
        "line 4\n", "line 4\n\nline 4, updated\n"
    )
    assert (
        _show(
            remote,
            "blame",
            "--porcelain",
            "-L",
            "/Pods are cheap/,+1",
            "main",
            "--",
            "k8s/pods.md",
        )
        .split("author-mail ")[1]
        .startswith("<kelvin@zumi.invalid>")
    )


@pytest.mark.parametrize(
    ("edit", "block"),
    [
        (
            lambda page: page.write_text(
                page.read_text().replace(NOTE, "Pods are slow to start.")
            ),
            f"line 2\\n{NOTE}",
        ),
        (
            lambda page: page.write_text(page.read_text().replace(f"{NOTE}\n", "")),
            f"line 2\\n{NOTE}",
        ),
        (lambda page: page.unlink(), "# Pods"),
        (lambda page: page.rename(page.with_name("moved.md")), "# Pods"),
    ],
    ids=["rewritten", "removed", "page deleted", "page moved"],
)
async def test_a_run_that_changes_the_users_line_is_refused(
    tmp_path: Path, edit: Callable[[Path], object], block: str
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        edit(checkout.path / "k8s/pods.md")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert failed.value.failures["k8s/pods.md"] == [f'{ADDED}"{block}"']
    assert _show(remote, "rev-parse", "main") == head


PARAGRAPH = "Pods are cheap to start.\nThey share one network namespace.\n"


def _add_paragraph(clone: Path) -> None:
    page = clone / "k8s/pods.md"
    page.write_text(page.read_text().replace("line 2\n\n", f"line 2\n\n{PARAGRAPH}\n"))


def _wrap(opening: str, closing: str) -> Callable[[str], str]:
    return lambda text: text.replace("line 2\n", f"line 2\n{opening}\n").replace(
        "line 3\n", f"line 3\n{closing}\n"
    )


@pytest.mark.parametrize(
    "edit",
    [
        _wrap("<!--", "-->"),
        _wrap("```", "```"),
        lambda text: text.replace(PARAGRAPH, f"{PARAGRAPH}===\n"),
        lambda text: text.replace(
            PARAGRAPH, PARAGRAPH.replace("start.\n", "start.\nNot really.\n")
        ),
        lambda text: text.replace(
            "line 1\n", "line 1\n\nPods are cheap to start.\n"
        ).replace("Pods are cheap to start.\nThey", "They"),
    ],
    ids=[
        "inside a comment",
        "inside a code block",
        "underlined into a heading",
        "a line put inside it",
        "matched to a copy",
    ],
)
async def test_a_run_that_changes_how_the_users_paragraph_reads_is_refused(
    tmp_path: Path, edit: Callable[[str], str]
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_paragraph)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(edit(page.read_text()))
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert list(failed.value.failures) == ["k8s/pods.md"]


async def test_a_comment_opened_in_the_paragraph_the_users_line_carries_on_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(
            page.read_text().replace(f"line 2\n{NOTE}\n", f"line 2 <!--\n{NOTE}\n-->\n")
        )
        with pytest.raises(PagesFailedChecks):
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")


async def test_the_runs_own_line_on_a_page_the_user_wrote_in_is_refused_when_changed(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace("line 4", "line 4, updated"))
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert failed.value.failures == {"k8s/pods.md": [f'{ADDED}"line 4"']}
    assert _show(remote, "rev-parse", "main") == head


async def test_a_merge_that_drops_a_line_the_user_wrote_meanwhile_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    access = _access(remote)

    async def redo(conflict: Conflict) -> str:
        return conflict.edited

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace("line 2", "line 2, by the run"))
        _push_as_user(
            remote,
            tmp_path,
            lambda clone: (clone / "k8s/pods.md").write_text(
                SEED.replace("line 2", NOTE)
            ),
        )
        landed = _show(remote, "rev-parse", "main")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, redo, (), "edit")
        page.write_text(
            page.read_text().replace(
                "line 2, by the run", f"{NOTE}\n\nline 2, by the run"
            )
        )
        await save_checkout(checkout, settings, access, redo, (), "fixed")

    assert failed.value.failures == {"k8s/pods.md": [f'{ADDED}"{NOTE}"']}
    assert _show(remote, "rev-parse", "main~1") == landed
    assert _show(remote, "show", "main:k8s/pods.md") == SEED.replace(
        "line 2", f"{NOTE}\n\nline 2, by the run"
    )
    assert "author-mail <kelvin@zumi.invalid>" in _show(
        remote, "blame", "--line-porcelain", "-L", "5,5", "main", "--", "k8s/pods.md"
    )


async def test_a_line_put_back_after_a_refused_save_is_still_the_users(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace(NOTE, "Pods are slow to start."))
        with pytest.raises(PagesFailedChecks):
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")
        page.write_text(
            page.read_text().replace("Pods are slow to start.", f"{NOTE}\n\nA flag.")
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "fixed")

    assert _show(remote, "log", "--format=%s", "main").splitlines() == [
        "fixed",
        "my note",
        "seed",
    ]
    assert "author-mail <kelvin@zumi.invalid>" in _show(
        remote, "blame", "--line-porcelain", "-L", "6,6", "main", "--", "k8s/pods.md"
    )


async def test_a_snapshot_the_user_edited_may_be_written_over(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    snapshot = "sources/src_000000000000.md"
    access = _access(remote)
    async with open_checkout(settings, access) as checkout:
        (checkout.path / "sources").mkdir()
        (checkout.path / snapshot).write_text("---\n---\n\n[1] Pods run.\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "seed")
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / snapshot).write_text("---\n---\n\n[1] Edited.\n"),
    )

    async with open_checkout(settings, access) as checkout:
        (checkout.path / snapshot).write_text("---\n---\n\n[1] Pods run.\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "snapshot")

    assert _show(remote, "show", f"main:{snapshot}") == "---\n---\n\n[1] Pods run.\n"


async def test_the_users_lines_are_the_committed_lines_the_research_agent_did_not_write(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)

    async with open_checkout(settings, _access(remote)) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(f"{NOTE}\n" + page.read_text())
        found = await user_lines(settings, checkout.path, "k8s/pods.md")
        new = await user_lines(settings, checkout.path, "k8s/new.md")

    assert found == [(7, NOTE)]
    assert new == []


async def test_a_crlf_page_the_run_edits_saves_and_keeps_the_users_lines(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(
            f"# Notes\r\n\r\n{NOTE}\r\n".encode()
        ),
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "notes.md"
        page.write_text(page.read_text() + "\nA line of the run's.\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "edit")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")

    assert _show(remote, "show", "main:notes.md") == (
        f"# Notes\n\n{NOTE}\n\nA line of the run's.\n"
    )
    assert found == [(1, "# Notes"), (2, ""), (3, NOTE)]


async def test_a_line_the_user_commits_with_the_research_agents_mail_is_the_users(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note, email=settings.author_email)

    async with open_checkout(settings, _access(remote)) as checkout:
        found = await user_lines(settings, checkout.path, "k8s/pods.md")

    assert found == [(6, NOTE)]


async def test_lines_the_user_only_moved_are_the_users(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    scheduled = "Pods are scheduled onto nodes by the scheduler."
    containers = "A pod runs one or more containers that share it."
    access = _access(remote)
    async with open_checkout(settings, access) as checkout:
        (checkout.path / "k8s/pods.md").write_text(
            f"# Pods\n\n{scheduled}\n\n{containers}\n"
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "write")
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "k8s/pods.md").write_text(
            f"# Pods\n\n{containers}\n\n{scheduled}\n"
        ),
    )

    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "k8s/pods.md")

    assert found == [(4, ""), (5, scheduled)]


@pytest.mark.parametrize(
    "edit",
    [
        lambda board: board.write_text('{"nodes": []}\n'),
        lambda board: board.unlink(),
        lambda board: board.rename(board.with_name("moved.canvas")),
    ],
    ids=["changed", "deleted", "moved"],
)
async def test_a_run_that_changes_a_file_the_user_last_committed_is_refused(
    tmp_path: Path, edit: Callable[[Path], object]
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "k8s/board.canvas").write_text('{"nodes": [1]}\n'),
    )
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        edit(checkout.path / "k8s/board.canvas")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert failed.value.failures == {
        "k8s/board.canvas": [
            (
                "it changes, moves or deletes a file the user last committed, which "
                "must stay as it is"
            )
        ]
    }
    assert _show(remote, "rev-parse", "main") == head


SECTION = "".join(f"line {number}\n\n" for number in range(1, 6))


def _note_above_the_section(note: str) -> Callable[[Path], None]:
    return lambda clone: (clone / "k8s/pods.md").write_text(
        SEED.replace("line 1\n", f"{note}\n\nline 1\n")
    )


@pytest.mark.parametrize(
    "note", ["Cheap pods.", "Pods are cheap to start, the vendor says."]
)
async def test_a_run_that_moves_its_lines_past_the_users_is_refused(
    tmp_path: Path, note: str
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _note_above_the_section(note))
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "k8s/pods.md").write_text(f"# Pods\n\n{SECTION}{note}\n\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "move")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "k8s/pods.md")

    assert failed.value.failures == {"k8s/pods.md": [f'{ADDED}"line 1"']}
    assert _show(remote, "rev-parse", "main") == head
    assert found == [(3, note), (4, "")]


@pytest.mark.parametrize("pushed", [True, False], ids=["pushed", "untracked"])
async def test_a_mailmap_does_not_change_who_wrote_a_line(tmp_path: Path, pushed: bool):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    mailmap = f"Kelvin <kelvin@zumi.invalid> <{settings.author_email}>\n"

    def edit(clone: Path) -> None:
        _add_note(clone)
        if pushed:
            (clone / ".mailmap").write_text(mailmap)

    _push_as_user(remote, tmp_path, edit)

    async with open_checkout(settings, _access(remote)) as checkout:
        (checkout.path / ".mailmap").write_text(mailmap)
        found = await user_lines(settings, checkout.path, "k8s/pods.md")
        fetched = await user_lines(
            settings, checkout.path, "k8s/pods.md", "refs/remotes/origin/main"
        )

    assert found == fetched == [(6, NOTE)]


@pytest.mark.parametrize(
    "edit",
    [
        lambda text: text.replace(PARAGRAPH, f"<details>\n\n{PARAGRAPH}\n</details>\n"),
        lambda text: text.replace(PARAGRAPH, f"<div hidden>\n\n{PARAGRAPH}\n</div>\n"),
        lambda text: text.replace("line 2\n", "line 2 <span hidden>\n"),
        lambda text: text.replace(PARAGRAPH, f"%%\n\n{PARAGRAPH}\n%%\n"),
        lambda text: text.replace("line 2\n", "line 2 %%\n"),
        lambda text: text.replace(PARAGRAPH, f"$$\n\n{PARAGRAPH}\n$$\n"),
        lambda text: "---\n" + text.replace(PARAGRAPH, f"{PARAGRAPH}\n---\n"),
        lambda text: "--- \n" + text.replace(PARAGRAPH, f"{PARAGRAPH}\n---\n"),
        lambda text: text.replace(PARAGRAPH, f"[^1]: Footnote.\n{PARAGRAPH}"),
        lambda text: text.replace("line 1\n", f"line 1\n\n{PARAGRAPH}").replace(
            f"line 2\n\n{PARAGRAPH}", f"line 2\n\n%%\n{PARAGRAPH}%%\n"
        ),
        lambda text: text.replace("line 1\n", f"line 1\n\n{PARAGRAPH}").replace(
            f"line 2\n\n{PARAGRAPH}",
            f"line 2\n\n<details>\n\n{PARAGRAPH}\n</details>\n",
        ),
        lambda text: text.replace("line 1\n", f"line 1\n\n{PARAGRAPH}").replace(
            f"line 2\n\n{PARAGRAPH}", f"line 2\n\n```\n{PARAGRAPH}```\n"
        ),
        lambda text: text.replace("line 1\n", "line 1\n\nNote\r```\n"),
        lambda text: "\ufeff---\n\n" + text.replace(PARAGRAPH, f"{PARAGRAPH}\n---\n"),
        lambda text: text.replace(
            PARAGRAPH, f"<!-- experiment modulo-hits\n\n{PARAGRAPH}\n-->\n"
        ),
    ],
    ids=[
        "inside details",
        "inside a hidden div",
        "after an inline tag",
        "inside a comment of Obsidian's",
        "after an inline comment of Obsidian's",
        "inside a maths block",
        "inside front matter",
        "inside front matter opened with a trailing space",
        "carrying on a footnote",
        "a copy above it, inside a comment of Obsidian's",
        "a copy above it, inside details",
        "a copy above it, inside a code block",
        "inside a code block a carriage return opens",
        "inside front matter a byte order mark opens",
        "inside a comment opened like an experiment's marker",
    ],
)
async def test_a_run_that_could_hide_the_users_lines_is_refused(
    tmp_path: Path, edit: Callable[[str], str]
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_paragraph)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(edit(page.read_text()))
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert list(failed.value.failures) == ["k8s/pods.md"]
    assert _show(remote, "rev-parse", "main") == head


@pytest.mark.parametrize(
    "block",
    [
        "<div hidden>\n\nline 6\n\n</div>",
        "line 6 <span hidden>",
        "%%\nline 6\n%%",
        "$$\nx\n$$",
        "[^1]: line 6",
        "[docs]: https://example.org/pods",
        "line 6\rline 7",
        "> [docs]: https://example.org/pods",
        "- [docs]: https://example.org/pods",
        "[the\ndocs]: https://example.org/pods",
        "[docs]:\nhttps://example.org/pods",
        "> [^1]: line 6",
        "- [^1]: line 6",
        "```dataviewjs\ndv.paragraph(1)\n```",
        "```dataview\nLIST\n```",
        "line 6 ^pods",
        "\ufeffline 6",
    ],
    ids=[
        "HTML",
        "an inline tag",
        "a comment",
        "maths",
        "a footnote",
        "a link",
        "a carriage return",
        "a link in a quote",
        "a link in a list",
        "a link with its label on two lines",
        "a link with its address on the next line",
        "a footnote in a quote",
        "a footnote in a list",
        "a DataviewJS block",
        "a Dataview query",
        "a block ID",
        "a byte order mark",
    ],
)
async def test_a_block_added_to_a_page_the_user_wrote_in_that_could_hide_lines_is_refused(
    tmp_path: Path, block: str
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_paragraph)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text() + f"\n{block}\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert failed.value.failures == {
        "k8s/pods.md": [MARKED + json.dumps(block.split("\n\n")[0], ensure_ascii=False)]
    }
    assert _show(remote, "rev-parse", "main") == head


async def test_a_line_carrying_on_the_users_paragraph_after_a_carriage_return_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(f"# Notes\r{NOTE}\n".encode()),
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_bytes(
            f"# Notes\r{NOTE}\nThey share one network namespace.\n".encode()
        )
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert failed.value.failures == {"notes.md": [f'{ADDED}"{NOTE}"']}


async def test_front_matter_added_to_a_page_the_user_wrote_in_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_paragraph)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text("---\ntags: [pods]\n---\n" + page.read_text())
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert failed.value.failures == {
        "k8s/pods.md": [f'{MARKED}"---\\ntags: [pods]\\n---"']
    }


async def test_a_page_put_back_as_fetched_after_a_refused_save_passes(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        fetched = page.read_text()
        page.write_text(fetched.replace(NOTE, "Pods are slow to start."))
        (checkout.path / "k8s/nodes.md").write_text("# Nodes\n")
        with pytest.raises(PagesFailedChecks):
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")
        page.write_text(fetched)
        await save_checkout(checkout, settings, access, _no_redo, (), "fixed")

    assert _show(remote, "rev-parse", "main~1") == head
    assert _show(remote, "show", "main:k8s/pods.md") == fetched
    assert _show(remote, "show", "main:k8s/nodes.md") == "# Nodes\n"


async def test_a_block_added_while_the_user_edits_the_page_lands_with_both_edits(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text() + "\nline 6, the run's\n")
        _push_as_user(
            remote,
            tmp_path,
            lambda clone: (clone / "k8s/pods.md").write_text(
                (clone / "k8s/pods.md").read_text().replace("line 1", "line 1, mine")
            ),
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert (
        _show(remote, "show", "main:k8s/pods.md")
        == SEED.replace("line 1", "line 1, mine").replace(
            "line 2\n", f"line 2\n{NOTE}\n"
        )
        + "\nline 6, the run's\n"
    )
    assert _show(remote, "log", "--format=%s", "main").splitlines() == [
        "add",
        "my note",
        "my note",
        "seed",
    ]


FLAG = "> [!warning] The sources say otherwise: pods take seconds [src_7f3a9c2e81b4:12]"


async def _note_carrying_on(remote: Path, tmp_path: Path, block: str) -> None:
    """Has the research agent write line 2 as block, then the user carry it on with
    NOTE, with no blank line between them"""
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    async with open_checkout(settings, _access(remote)) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace("line 2\n", f"{block}line 2\n"))
        await save_checkout(checkout, settings, _access(remote), _no_redo, (), "block")
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "k8s/pods.md").write_text(
            (clone / "k8s/pods.md")
            .read_text()
            .replace(f"{block}line 2\n", f"{block}line 2\n{NOTE}\n")
        ),
    )


@pytest.mark.parametrize("block", ["", "- ", "> "], ids=["paragraph", "list", "quote"])
async def test_a_flag_after_the_whole_block_the_users_line_carries_on_lands(
    tmp_path: Path, block: str
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _note_carrying_on(remote, tmp_path, block)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace(f"{NOTE}\n", f"{NOTE}\n\n{FLAG}\n\n"))
        await save_checkout(checkout, settings, access, _no_redo, (), "flag")

    assert f"{block}line 2\n{NOTE}\n\n{FLAG}\n\n" in _show(
        remote, "show", "main:k8s/pods.md"
    )


@pytest.mark.parametrize("block", ["- ", "> "], ids=["list", "quote"])
async def test_a_blank_line_between_the_block_and_the_users_line_carrying_it_on_is_refused(
    tmp_path: Path, block: str
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _note_carrying_on(remote, tmp_path, block)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(
            page.read_text().replace(
                f"{block}line 2\n{NOTE}\n", f"{block}line 2, updated\n\n{NOTE}\n"
            )
        )
        with pytest.raises(PagesFailedChecks):
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")


def _git(repo: Path, *args: str | bytes, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, input=stdin
    ).stdout


async def test_a_run_that_deletes_the_users_page_with_a_name_that_isnt_utf8_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    user = tmp_path / "user"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(user))
    blob = _git(user, "hash-object", "-w", "--stdin", stdin=f"{NOTE}\n".encode())
    _git(
        user,
        "update-index",
        "--add",
        "--cacheinfo",
        b"100644," + blob.strip() + b",caf\xe9.md",
    )
    _git(
        user,
        "-c",
        "user.name=Kelvin",
        "-c",
        "user.email=kelvin@zumi.invalid",
        "commit",
        "--quiet",
        "--message",
        "my note",
    )
    _git(user, "push", "--quiet", str(remote), "HEAD:main")
    head = _show(remote, "rev-parse", "main")
    run = tmp_path / "run"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(run))
    _git(run, "remote", "add", "origin", str(remote))
    _git(run, "fetch", "--quiet", "origin")
    _git(run, "update-ref", "refs/heads/main", "refs/remotes/origin/main")

    with pytest.raises(PagesFailedChecks) as failed:
        await save_checkout(
            Checkout(path=run, index=tmp_path / "index.sqlite", base=None),
            settings,
            _access(remote),
            _no_redo,
            (),
            "delete",
        )

    assert failed.value.failures == {"caf\udce9.md": [f'{ADDED}"{NOTE}"']}
    assert _show(remote, "rev-parse", "main") == head


async def test_the_users_lines_of_a_page_git_cant_blame_fail(tmp_path: Path):
    settings = _settings(tmp_path)
    repo = tmp_path / "wiki"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(repo))
    for text in (f"{NOTE}\n", f"{NOTE}\nThey share one network namespace.\n"):
        (repo / "pods.md").write_text(text)
        _git(repo, "add", "pods.md")
        _git(
            repo,
            "-c",
            "user.name=Kelvin",
            "-c",
            "user.email=kelvin@zumi.invalid",
            "commit",
            "--quiet",
            "--message",
            "my note",
        )
    first = _git(repo, "rev-parse", "HEAD~1:pods.md").decode().strip()
    (repo / ".git/objects" / first[:2] / first[2:]).unlink()

    with pytest.raises(WikiFailed):
        await user_lines(settings, repo, "pods.md", "HEAD")
    assert await user_lines(settings, repo, "nodes.md", "HEAD") == []


@pytest.mark.parametrize(
    ("fetched", "lines"),
    [
        (
            b"# Notes\n\nfirst\rsecond\n\nthird\n",
            [
                (1, "# Notes"),
                (2, ""),
                (3, "first"),
                (4, "second"),
                (5, ""),
                (6, "third"),
            ],
        ),
        (
            b"# Notes\rfirst\r\rthird\r",
            [(1, "# Notes"), (2, "first"), (3, ""), (4, "third")],
        ),
    ],
    ids=["inside a line", "ending every line"],
)
async def test_a_block_added_with_deepagents_to_a_users_page_with_carriage_returns_keeps_their_lines(
    tmp_path: Path, fetched: bytes, lines: list[tuple[int, str]]
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "notes.md").write_bytes(fetched)
    )
    access = _access(remote)
    block = "A block of the run's [src_7f3a9c2e81b4:1]."

    async with open_checkout(settings, access) as checkout:
        edited = FilesystemBackend(root_dir=checkout.path, virtual_mode=True).edit(
            "/notes.md", "third", f"third\n\n{block}"
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "add")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")
        rewritten = FilesystemBackend(root_dir=checkout.path, virtual_mode=True).edit(
            "/notes.md", "third", "3rd"
        )
        with pytest.raises(PagesFailedChecks):
            await save_checkout(checkout, settings, access, _no_redo, (), "rewrite")

    assert edited.error is None
    assert rewritten.error is None
    assert _git(remote, "show", "main:notes.md") == (
        fetched + (b"" if fetched.endswith(b"\n") else b"\n") + f"\n{block}\n".encode()
    )
    assert found == lines


async def test_a_block_added_between_the_users_lines_a_carriage_return_alone_ends_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(b"# Notes\rfirst\r\rthird\r"),
    )
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        FilesystemBackend(root_dir=checkout.path, virtual_mode=True).edit(
            "/notes.md", "first", "first\n\nA block."
        )
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert failed.value.failures == {"notes.md": [f'{SPLIT}"A block."']}
    assert _show(remote, "rev-parse", "main") == head


async def test_a_block_the_merge_model_redoes_on_a_users_page_with_carriage_returns_keeps_their_lines(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(b"# Notes\rfirst\r\rthird\r"),
    )
    access = _access(remote)

    async def redo(conflict: Conflict) -> str:
        return conflict.current.replace("\r", "\n") + "\nA block.\n"

    async with open_checkout(settings, access) as checkout:
        FilesystemBackend(root_dir=checkout.path, virtual_mode=True).edit(
            "/notes.md", "third", "third\n\nA block."
        )
        _push_as_user(
            remote,
            tmp_path,
            lambda clone: (clone / "notes.md").write_bytes(
                b"# Notes\rfirst, mine\r\rthird\r"
            ),
        )
        await save_checkout(checkout, settings, access, redo, (), "add")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")

    assert _git(remote, "show", "main:notes.md") == (
        b"# Notes\rfirst, mine\r\rthird\r\n\nA block.\n"
    )
    assert found == [(1, "# Notes"), (2, "first, mine"), (3, ""), (4, "third")]


async def test_a_run_that_joins_the_users_lines_with_a_carriage_return_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_text("first\nsecond\n"),
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_bytes(b"first\rsecond\n\nA block.\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert failed.value.failures == {"notes.md": [f'{ADDED}"first\\nsecond"']}


async def test_the_users_lines_are_numbered_as_deepagents_reads_them(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(
            b"# Notes\r\n\r\nfirst\rsecond\r\rthird\n"
        ),
    )

    async with open_checkout(settings, _access(remote)) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")
        read = FilesystemBackend(root_dir=checkout.path, virtual_mode=True).read(
            "/notes.md"
        )

    assert read.file_data is not None
    assert found == [
        (1, "# Notes"),
        (2, ""),
        (3, "first"),
        (4, "second"),
        (5, ""),
        (6, "third"),
    ]
    assert found == list(enumerate(read.file_data["content"].split("\n"), 1))[:-1]


@pytest.mark.parametrize("ref", ["HEAD", None], ids=["at a ref", "in the working tree"])
async def test_the_users_lines_of_a_page_whose_text_git_lost_fail(
    tmp_path: Path, ref: str | None
):
    settings = _settings(tmp_path)
    repo = tmp_path / "wiki"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(repo))
    (repo / "pods.md").write_text(f"{NOTE}\n")
    _git(repo, "add", "pods.md")
    _git(
        repo,
        "-c",
        "user.name=Kelvin",
        "-c",
        "user.email=kelvin@zumi.invalid",
        "commit",
        "--quiet",
        "--message",
        "my note",
    )
    blob = _git(repo, "rev-parse", "HEAD:pods.md").decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(WikiFailed):
        await user_lines(settings, repo, "pods.md", ref)


@pytest.mark.parametrize(
    ("written", "failures"),
    [
        ("User \ufffd line\n\nA block.\n".encode(), None),
        (b"User \xfe line\n\nA block.\n", {"notes.md": [f'{ADDED}"User \\xff line"']}),
    ],
    ids=["as shown", "with other bytes"],
)
async def test_a_users_line_that_isnt_utf8_keeps_its_bytes(
    tmp_path: Path, written: bytes, failures: dict[str, list[str]] | None
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "notes.md").write_bytes(b"User \xff line\n"),
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_bytes(written)
        try:
            await save_checkout(checkout, settings, access, _no_redo, (), "add")
            refused = None
        except PagesFailedChecks as failed:
            refused = failed.failures
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")

    assert refused == failures
    assert _git(remote, "show", "main:notes.md") == (
        b"User \xff line\n" + (b"" if failures else b"\nA block.\n")
    )
    assert found == [(1, "User \ufffd line")]


@pytest.mark.parametrize(
    ("fetched", "lines"),
    [
        (
            b"# Notes\n\nUser \xff line\n",
            [(1, "# Notes"), (2, ""), (3, "User \ufffd line")],
        ),
        (b"# Notes\rUser \xff line\n", [(1, "# Notes"), (2, "User \ufffd line")]),
    ],
    ids=["line feeds", "a carriage return alone"],
)
async def test_a_block_written_with_the_users_page_as_search_wiki_reads_it_keeps_their_bytes(
    tmp_path: Path, fetched: bytes, lines: list[tuple[int, str]]
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "notes.md").write_bytes(fetched)
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        shown = (checkout.path / "notes.md").read_text(errors="replace")
        written = FilesystemBackend(root_dir=checkout.path, virtual_mode=True).write(
            "/notes.md", f"{shown}\nA block.\n"
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "add")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")

    assert written.error is None
    assert _git(remote, "show", "main:notes.md") == fetched + b"\nA block.\n"
    assert found == lines


async def test_a_users_page_written_back_with_only_its_carriage_returns_as_line_feeds_pushes_nothing(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "notes.md").write_bytes(b"a\rb\n")
    )
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_bytes(b"a\nb\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "rewrite")

    assert _show(remote, "rev-parse", "main") == head


@pytest.mark.parametrize("ref", ["HEAD", None], ids=["at a ref", "in the working tree"])
async def test_the_users_lines_of_a_page_whose_folder_git_lost_fail(
    tmp_path: Path, ref: str | None
):
    settings = _settings(tmp_path)
    repo = tmp_path / "wiki"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(repo))
    (repo / "k8s").mkdir()
    (repo / "k8s/pods.md").write_text(f"{NOTE}\n")
    _git(repo, "add", "k8s/pods.md")
    _git(
        repo,
        "-c",
        "user.name=Kelvin",
        "-c",
        "user.email=kelvin@zumi.invalid",
        "commit",
        "--quiet",
        "--message",
        "my note",
    )
    tree = _git(repo, "rev-parse", "HEAD:k8s").decode().strip()
    (repo / ".git/objects" / tree[:2] / tree[2:]).unlink()

    with pytest.raises(WikiFailed):
        await user_lines(settings, repo, "k8s/pods.md", ref)


async def test_the_users_lines_of_a_page_named_like_a_pathspec_are_its_own(
    tmp_path: Path,
):
    settings = _settings(tmp_path)
    repo = tmp_path / "wiki"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(repo))
    (repo / ":(top)pods.md").write_text(f"{NOTE}\n")
    _git(repo, "add", "--all")
    _git(
        repo,
        "-c",
        "user.name=Kelvin",
        "-c",
        "user.email=kelvin@zumi.invalid",
        "commit",
        "--quiet",
        "--message",
        "my note",
    )

    assert await user_lines(settings, repo, ":(top)pods.md", "HEAD") == [(1, NOTE)]
    assert await user_lines(settings, repo, ":(top)pods.md") == [(1, NOTE)]


@pytest.mark.parametrize(
    ("written", "landed", "pushed"),
    [
        (b"a\nb\n\nA block.\n", b"a\r\nb\r\n\nA block.\n", True),
        (b"a\nb\n", b"a\r\nb\r\n", False),
    ],
    ids=["a block added", "written back only"],
)
async def test_a_crlf_page_of_the_users_keeps_its_crlfs_when_their_gitattributes_would_change_them(
    tmp_path: Path, written: bytes, landed: bytes, pushed: bool
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "notes.md").write_bytes(b"a\r\nb\r\n")
    )

    def add_attributes(clone: Path) -> None:
        (clone / ".git/info/attributes").write_text("* -text\n")
        (clone / ".gitattributes").write_text("* text\n")

    _push_as_user(remote, tmp_path, add_attributes)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_bytes(written)
        await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert _git(remote, "show", "main:notes.md") == landed
    assert (_show(remote, "rev-parse", "main") != head) == pushed


async def test_a_file_the_user_last_committed_stays_as_it_is_when_their_gitattributes_would_change_it(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / "board.canvas").write_bytes(b'{"nodes": []}\r\n'),
    )

    def add_attributes(clone: Path) -> None:
        (clone / ".git/info/attributes").write_text("* -text\n")
        (clone / ".gitattributes").write_text("* text eol=crlf\n")

    _push_as_user(remote, tmp_path, add_attributes)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_text("# Notes\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert _git(remote, "show", "main:board.canvas") == b'{"nodes": []}\r\n'
    assert _git(remote, "show", "main:notes.md") == b"# Notes\n"


def _push_a_picture_kept_out_of_lfs(remote: Path, tmp_path: Path) -> None:
    """Pushes a picture as the user, then a .gitattributes that would keep it in Git
    LFS, the way a git client without Git LFS leaves it in the repo as it is"""
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "pic.png").write_bytes(b"PNG\n")
    )
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / ".gitattributes").write_text(
            "*.png filter=lfs diff=lfs merge=lfs -text\n"
        ),
    )


async def test_a_run_that_edits_nothing_in_a_wiki_with_a_users_file_out_of_lfs_pushes_nothing(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_a_picture_kept_out_of_lfs(remote, tmp_path)
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        await save_checkout(checkout, settings, access, _no_redo, (), "none")

    assert _show(remote, "rev-parse", "main") == head


async def test_a_users_file_out_of_lfs_stays_as_it_is_while_the_runs_files_land(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_a_picture_kept_out_of_lfs(remote, tmp_path)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "notes.md").write_text("# Notes\n")
        (checkout.path / "chart.png").write_bytes(b"PNG\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert _git(remote, "show", "main:pic.png") == b"PNG\n"
    assert _git(remote, "show", "main:notes.md") == b"# Notes\n"
    assert _git(remote, "show", "main:chart.png").startswith(
        b"version https://git-lfs.github.com/spec/v1\n"
    )


async def test_a_run_that_changes_a_file_the_user_last_committed_named_like_a_pathspec_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_as_user(
        remote, tmp_path, lambda clone: (clone / "a*.canvas").write_text("{}\n")
    )
    access = _access(remote)
    async with open_checkout(settings, access) as checkout:
        (checkout.path / "ab.canvas").write_text("{}\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "add")
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "a*.canvas").write_text('{"nodes": []}\n')
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert failed.value.failures == {
        "a*.canvas": [
            (
                "it changes, moves or deletes a file the user last committed, which "
                "must stay as it is"
            )
        ]
    }
    assert _show(remote, "rev-parse", "main") == head


@pytest.mark.parametrize(
    ("page", "landed"),
    [("b.md", b"# Second\n"), ("a.md", b"# First\n# Second\n")],
    ids=["another page", "the same page"],
)
async def test_a_users_file_out_of_lfs_stays_as_it_is_while_the_run_is_rebased(
    tmp_path: Path, page: str, landed: bytes
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_a_picture_kept_out_of_lfs(remote, tmp_path)
    access = _access(remote)

    async def redo(conflict: Conflict) -> str:
        return "# First\n# Second\n"

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "a.md").write_text("# First\n")
        (second.path / page).write_text("# Second\n")
        await save_checkout(first, settings, access, _no_redo, (), "first")
        await save_checkout(second, settings, access, redo, (), "second")

    assert _git(remote, "show", "main:pic.png") == b"PNG\n"
    assert _git(remote, "show", f"main:{page}") == landed
    assert _show(remote, "log", "-2", "--format=%s", "main").split() == [
        "second",
        "first",
    ]


async def test_a_run_rebased_on_a_page_past_a_users_file_pushed_out_of_lfs_meanwhile_lands(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    _push_a_picture_kept_out_of_lfs(remote, tmp_path)
    access = _access(remote)

    def push_the_picture_out_of_lfs(clone: Path) -> None:
        (clone / ".git/info/attributes").write_text("*.png !filter\n")
        (clone / "pic.png").write_bytes(b"PNG2\n")

    async def redo(conflict: Conflict) -> str:
        return "# First\n# Second\n"

    async with (
        open_checkout(settings, access) as first,
        open_checkout(settings, access) as second,
    ):
        (first.path / "a.md").write_text("# First\n")
        (second.path / "a.md").write_text("# Second\n")
        await save_checkout(first, settings, access, _no_redo, (), "first")
        _push_as_user(remote, tmp_path, push_the_picture_out_of_lfs)
        await save_checkout(second, settings, access, redo, (), "second")

    assert _git(remote, "show", "main:pic.png") == b"PNG2\n"
    assert _git(remote, "show", "main:a.md") == b"# First\n# Second\n"
    assert _show(remote, "log", "-1", "--format=%s", "main").strip() == "second"


async def test_a_run_lands_past_more_of_the_users_files_out_of_lfs_than_one_command_line_holds(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    pictures = [
        f"{'d' * 200}/{'p' * 240}{number:05d}.png"
        for number in range(os.sysconf("SC_ARG_MAX") // 450 + 1)
    ]

    def push_the_pictures(clone: Path) -> None:
        (clone / pictures[0]).parent.mkdir()
        for picture in pictures:
            (clone / picture).write_bytes(picture.encode())

    _push_as_user(remote, tmp_path, push_the_pictures)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / ".gitattributes").write_text(
            "*.png filter=lfs diff=lfs merge=lfs -text\n"
        ),
    )
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        for picture in pictures:
            os.utime(checkout.path / picture, (1, 1))
        (checkout.path / "notes.md").write_text("# Notes\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "add")

    assert _git(remote, "show", "main:notes.md") == b"# Notes\n"
    assert _git(remote, "show", f"main:{pictures[-1]}") == pictures[-1].encode()


async def test_the_users_files_out_of_lfs_with_names_git_quotes_stay_as_they_are(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    pictures = ['"quoted".png', "back\\slash.png", "new\nline\r.png", "ünï\tcode.png"]

    def push_the_pictures(clone: Path) -> None:
        for picture in pictures:
            (clone / picture).write_bytes(picture.encode())

    _push_as_user(remote, tmp_path, push_the_pictures)
    _push_as_user(
        remote,
        tmp_path,
        lambda clone: (clone / ".gitattributes").write_text(
            "*.png filter=lfs diff=lfs merge=lfs -text\n"
        ),
    )
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        for picture in pictures:
            os.utime(checkout.path / picture, (1, 1))
        await save_checkout(checkout, settings, access, _no_redo, (), "none")

    assert _show(remote, "rev-parse", "main") == head
