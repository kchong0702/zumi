from pathlib import Path

import pytest

from src.infrastructure.wiki import PAGE_CHECKS
from src.infrastructure.wiki.checks import maths_renders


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
        "`$\\frac{1}{$` is code",
        "```\n$\\frac{1}{$\n```",
        "Costs $5 and $6",
    ],
)
def test_maths_katex_renders_passes(tmp_path: Path, maths: str):
    assert not maths_renders(
        _page(tmp_path, f"# Maths\n\n{maths}\n"), {"notes.md": ""}, ()
    )


def test_maths_katex_cant_render_fails_with_katexs_reason(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$\\frac{1}{$ and $\\foo x$\n")

    assert maths_renders(root, {"notes.md": ""}, ()) == {
        "notes.md": [
            (
                "KaTeX can't render $\\frac{1}{$: Unexpected end of input in a macro "
                "argument, expected '}' at end of input: \\frac{1}{"
            ),
            (
                "KaTeX can't render $\\foo x$: Undefined control sequence: \\foo at "
                "position 1: \\\u0332f\u0332o\u0332o\u0332 \u0332x"
            ),
        ]
    }


def test_a_display_only_environment_fails_inline_and_passes_as_a_block(
    tmp_path: Path,
):
    aligned = "\\begin{align} a &= b \\end{align}"

    assert maths_renders(
        _page(tmp_path, f"# Maths\n\n${aligned}$\n"), {"notes.md": ""}, ()
    ) == {
        "notes.md": [
            (
                f"KaTeX can't render ${aligned}$: {{align}} can be used only in display "
                "mode."
            )
        ]
    }
    assert not maths_renders(
        _page(tmp_path, f"# Maths\n\n$$\n{aligned}\n$$\n"), {"notes.md": ""}, ()
    )


def test_latex_katex_reads_as_not_latex_fails(tmp_path: Path):
    failures = maths_renders(
        _page(tmp_path, "# Maths\n\n$\\htmlClass{a}{b}$\n"), {"notes.md": ""}, ()
    )

    assert failures["notes.md"][0].startswith(
        "KaTeX can't render $\\htmlClass{a}{b}$: LaTeX-incompatible input"
    )


def test_only_maths_the_page_as_last_fetched_lacks_fails(tmp_path: Path):
    before = "# Maths\n\nThe user wrote $\\foo$.\n"
    root = _page(tmp_path, before + "\nThen $\\bar x$ and $\\baz$.\n")

    assert maths_renders(root, {"notes.md": before}, ()) == {
        "notes.md": [
            (
                "KaTeX can't render $\\baz$: Undefined control sequence: \\baz at "
                "position 1: \\\u0332b\u0332a\u0332z\u0332"
            )
        ]
    }
    assert not maths_renders(_page(tmp_path, before), {"notes.md": before}, ())


def test_every_page_check_includes_maths_renders():
    assert maths_renders in PAGE_CHECKS


def test_maths_whose_bytes_arent_utf8_or_hold_nul_fails_without_crashing(
    tmp_path: Path,
):
    (tmp_path / "notes.md").write_bytes(b"# Maths\n\n$x\xe9$ and $y\x00$\n")

    assert [
        reason.split(":")[0]
        for reason in maths_renders(tmp_path, {"notes.md": ""}, ())["notes.md"]
    ] == ["KaTeX can't render $x�$", "KaTeX can't render $y�$"]


def test_a_block_katex_cant_render_is_named_as_a_block(tmp_path: Path):
    root = _page(tmp_path, "# Maths\n\n$$\n\\frac{1}{\n$$\n")

    assert maths_renders(root, {"notes.md": ""}, ())["notes.md"][0].startswith(
        "KaTeX can't render $$\n\\frac{1}{\n$$: "
    )
