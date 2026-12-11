import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from src.infrastructure.wiki import (
    Conflict,
    PagesFailedChecks,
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
        page.write_text(page.read_text().replace("line 4", "line 4, updated"))
        await save_checkout(checkout, settings, access, _no_redo, (), "update")

    landed = _show(remote, "show", "main:k8s/pods.md")
    assert f"line 2\n{NOTE}\n" in landed
    assert "line 4, updated" in landed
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


async def test_a_flag_on_its_own_line_after_the_users_line_lands(tmp_path: Path):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_note)
    access = _access(remote)
    flag = "> [!warning] The sources say pods take seconds to start."

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text().replace(f"{NOTE}\n", f"{NOTE}\n{flag}\n"))
        await save_checkout(checkout, settings, access, _no_redo, (), "flag")

    assert f"{NOTE}\n{flag}\n" in _show(remote, "show", "main:k8s/pods.md")


@pytest.mark.parametrize(
    "edit",
    [
        lambda page: page.write_text(
            page.read_text().replace(NOTE, "Pods are slow to start.")
        ),
        lambda page: page.write_text(page.read_text().replace(f"{NOTE}\n", "")),
        lambda page: page.unlink(),
        lambda page: page.rename(page.with_name("moved.md")),
    ],
    ids=["rewritten", "removed", "page deleted", "page moved"],
)
async def test_a_run_that_changes_the_users_line_is_refused(
    tmp_path: Path, edit: Callable[[Path], object]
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

    assert failed.value.failures["k8s/pods.md"] == [
        (
            "it changes, splits, moves into another kind of block or drops these lines "
            "the user wrote, which must stay as written, together and in order: "
            f'"{NOTE}"'
        )
    ]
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


async def test_the_runs_line_split_from_the_users_by_a_blank_line_may_change(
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
            page.read_text().replace(
                f"line 2\n{NOTE}\n", f"line 2, updated\n\n{NOTE}\n"
            )
        )
        await save_checkout(checkout, settings, access, _no_redo, (), "edit")

    assert f"line 2, updated\n\n{NOTE}\n" in _show(remote, "show", "main:k8s/pods.md")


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
                "line 2, by the run", f"{NOTE}\nline 2, by the run"
            )
        )
        await save_checkout(checkout, settings, access, redo, (), "fixed")

    assert list(failed.value.failures) == ["k8s/pods.md"]
    assert _show(remote, "rev-parse", "main~1") == landed
    assert _show(remote, "show", "main:k8s/pods.md") == SEED.replace(
        "line 2", f"{NOTE}\nline 2, by the run"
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
            page.read_text().replace("Pods are slow to start.", f"{NOTE}\nA flag.")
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
        page.write_text(page.read_text() + "A line of the run's.\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "edit")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "notes.md")

    assert _show(remote, "show", "main:notes.md") == (
        f"# Notes\n\n{NOTE}\nA line of the run's.\n"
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


async def test_a_long_line_of_the_users_the_run_moves_its_lines_past_stays_theirs(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    note = "Pods are cheap to start, the vendor says."
    _push_as_user(remote, tmp_path, _note_above_the_section(note))
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "k8s/pods.md").write_text(f"# Pods\n\n{SECTION}{note}\n\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "move")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "k8s/pods.md")

    assert _show(remote, "show", "main:k8s/pods.md") == f"# Pods\n\n{SECTION}{note}\n\n"
    assert found == [(13, note), (14, "")]


async def test_a_run_that_moves_its_lines_past_a_short_line_of_the_users_is_refused(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    note = "Cheap pods."
    _push_as_user(remote, tmp_path, _note_above_the_section(note))
    access = _access(remote)
    head = _show(remote, "rev-parse", "main")

    async with open_checkout(settings, access) as checkout:
        (checkout.path / "k8s/pods.md").write_text(f"# Pods\n\n{SECTION}{note}\n\n")
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "move")
    async with open_checkout(settings, access) as checkout:
        found = await user_lines(settings, checkout.path, "k8s/pods.md")

    assert failed.value.failures == {
        "k8s/pods.md": [
            (
                "git no longer credits these lines the user wrote to the user, since "
                "the edit moves them or moves lines past them; keep your lines on the "
                f'same side of them as before: "{note}\\n"'
            )
        ]
    }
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
        lambda text: text.replace(PARAGRAPH, f"[^1]: Footnote.\n{PARAGRAPH}"),
    ],
    ids=[
        "inside details",
        "inside a hidden div",
        "after an inline tag",
        "inside a comment of Obsidian's",
        "after an inline comment of Obsidian's",
        "inside a maths block",
        "inside front matter",
        "carrying on a footnote",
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


async def test_html_after_the_users_last_line_lands_but_not_moved_above_it(
    tmp_path: Path,
):
    remote = _remote(tmp_path)
    settings = _settings(tmp_path)
    await _seed(remote, settings)
    _push_as_user(remote, tmp_path, _add_paragraph)
    access = _access(remote)

    async with open_checkout(settings, access) as checkout:
        page = checkout.path / "k8s/pods.md"
        page.write_text(page.read_text() + "\n<div hidden>\n\nline 6\n\n</div>\n")
        await save_checkout(checkout, settings, access, _no_redo, (), "add")
        landed = _show(remote, "rev-parse", "main")
        page.write_text(
            page.read_text()
            .replace("\n<div hidden>\n\nline 6\n\n</div>\n", "\nline 6\n")
            .replace(PARAGRAPH, f"<div hidden>\n\n{PARAGRAPH}\n</div>\n")
        )
        with pytest.raises(PagesFailedChecks) as failed:
            await save_checkout(checkout, settings, access, _no_redo, (), "move")

    assert failed.value.failures == {
        "k8s/pods.md": [
            (
                "it adds, removes, moves or changes HTML, a %% or $$, or a footnote "
                "definition above this line the user wrote, which could hide it or "
                "change how it shows; keep those above the user's lines as they were: "
                '"Pods are cheap to start."'
            )
        ]
    }
    assert _show(remote, "rev-parse", "main") == landed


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
