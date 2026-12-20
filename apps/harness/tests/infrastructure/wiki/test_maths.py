import time
from pathlib import Path

import pytest

from src.core.config import MathsSettings
from src.infrastructure.wiki import page_checks
from src.infrastructure.wiki.checks import maths_renders

MATHS = MathsSettings()


def _page(root: Path, text: str) -> Path:
    (root / "notes.md").write_text(text)
    return root


@pytest.mark.parametrize(
    "maths",
    [
        "$a^2 + b^2 = c^2$",
        "$\\frac{d}{dx} \\sin x = \\cos x$",
        "$$\n\\int_0^1 x^2 \\, dx = \\frac{1}{3}\n$$",
        "$$\n\\begin{aligned} a &= b \\\\ c &= d \\end{aligned}\n$$",
        "$\\ce{H2O}$",
        "$\\require{physics}\\qty(\\frac{1}{2})$",
        "`$\\frac{1}{$` is code",
        "```\n$\\frac{1}{$\n```",
        "Costs $5 and $6",
    ],
)
def test_maths_mathjax_renders_passes(tmp_path: Path, maths: str):
    assert not maths_renders(
        MATHS, _page(tmp_path, f"# Maths\n\n{maths}\n"), {"notes.md": ""}, ()
    )


def test_maths_mathjax_cant_render_fails_with_mathjaxs_reason(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$\\frac{1}{$ and $\\foo x$\n")

    assert maths_renders(MATHS, root, {"notes.md": ""}, ()) == {
        "notes.md": [
            "MathJax can't render $\\frac{1}{$: Missing close brace",
            "MathJax can't render $\\foo x$: Undefined control sequence \\foo",
        ]
    }


@pytest.mark.parametrize(
    "katex_only", ["\\Reals", "\\darr", "\\includegraphics{a.png}", "\\htmlClass{a}{b}"]
)
def test_maths_only_katex_renders_fails(tmp_path: Path, katex_only: str):
    root = _page(tmp_path, f"# Maths\n\n${katex_only}$\n")

    assert maths_renders(MATHS, root, {"notes.md": ""}, ()) == {
        "notes.md": [
            f"MathJax can't render ${katex_only}$: Undefined control sequence "
            + katex_only.split("{")[0]
        ]
    }


def test_maths_that_turns_off_mathjaxs_errors_fails(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$\\require{noerrors}\\frac{1}{$\n")

    assert maths_renders(MATHS, root, {"notes.md": ""}, ()) == {
        "notes.md": [
            (
                "MathJax can't render $\\require{noerrors}\\frac{1}{$: Extension "
                '"[tex]/noerrors" is not allowed to be loaded'
            )
        ]
    }


def test_each_equation_is_rendered_on_its_own(tmp_path: Path):
    root = _page(
        tmp_path,
        "# Maths\n\n$\\newcommand{\\R}{\\mathbb{R}}\\R$ and $\\R$\n",
    )

    assert maths_renders(MATHS, root, {"notes.md": ""}, ()) == {
        "notes.md": ["MathJax can't render $\\R$: Undefined control sequence \\R"]
    }


def test_only_maths_the_page_as_last_fetched_lacks_fails(tmp_path: Path):
    before = "# Maths\n\nThe user wrote $\\foo$.\n"
    root = _page(tmp_path, before + "\nThen $\\bar x$ and $\\baz$.\n")

    assert maths_renders(MATHS, root, {"notes.md": before}, ()) == {
        "notes.md": ["MathJax can't render $\\baz$: Undefined control sequence \\baz"]
    }
    assert not maths_renders(MATHS, _page(tmp_path, before), {"notes.md": before}, ())


async def test_the_page_checks_include_the_maths_check(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$\\Reals$\n")

    assert [
        reasons
        for check in page_checks(MATHS)
        if (reasons := await check(root, {"notes.md": ""}, ()))
    ] == [
        {
            "notes.md": [
                "MathJax can't render $\\Reals$: Undefined control sequence \\Reals"
            ]
        }
    ]


def test_maths_too_long_fails_without_being_rendered_and_the_rest_is_checked(
    tmp_path: Path,
):
    long = "x+" * 50 + "\\foo"
    root = _page(tmp_path, f"# Maths\n\n${long}$ and $\\bar y$ and $\\baz$\n")

    assert maths_renders(MathsSettings(max_chars=100), root, {"notes.md": ""}, ()) == {
        "notes.md": [
            (
                f"the maths ${long[:60]}…$ is 104 characters, longer than 100; split it "
                "into shorter pieces"
            ),
            "MathJax can't render $\\baz$: Undefined control sequence \\baz",
        ]
    }


def test_a_page_adding_too_much_maths_fails_without_any_being_rendered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    before = "# Maths\n\n$a$ and $b$\n"
    root = _page(tmp_path, before + "\n$a$ and $c$ and $\\foo$\n")
    monkeypatch.setenv("PATH", "")

    assert maths_renders(
        MathsSettings(max_per_page=2), root, {"notes.md": before}, ()
    ) == {
        "notes.md": [
            (
                "it adds 3 pieces of maths, more than the 2 a page may add at once; put "
                "some on another page"
            )
        ]
    }


def test_maths_mathjax_takes_too_long_on_fails_each_page_that_adds_maths_in_time(
    tmp_path: Path,
):
    (tmp_path / "slow.md").write_text("# Slow\n\n$" + "x+" * 20000 + "y$\n")
    (tmp_path / "plain.md").write_text("# Plain\n\nNo maths.\n")

    began = time.monotonic()
    failures = maths_renders(
        MathsSettings(max_chars=100_000, timeout_s=0.5),
        tmp_path,
        {"slow.md": "", "plain.md": ""},
        (),
    )

    assert time.monotonic() - began < 2
    assert failures == {
        "slow.md": [
            (
                "MathJax took longer than 0.5 s to render the maths this save adds; use "
                "fewer or shorter pieces of maths"
            )
        ]
    }


def test_maths_whose_bytes_arent_utf8_or_hold_nul_is_checked_without_crashing(
    tmp_path: Path,
):
    (tmp_path / "notes.md").write_bytes(b"# Maths\n\n$x\xe9$ and $y\x00 \\foo$\n")

    assert maths_renders(MATHS, tmp_path, {"notes.md": ""}, ()) == {
        "notes.md": [
            "MathJax can't render $y\ufffd \\foo$: Undefined control sequence \\foo"
        ]
    }


def test_a_block_mathjax_cant_render_is_named_as_a_block(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$$\n\\frac{1}{\n$$\n")

    assert maths_renders(MATHS, root, {"notes.md": ""}, ())["notes.md"] == [
        "MathJax can't render $$\n\\frac{1}{\n$$: Missing close brace"
    ]
