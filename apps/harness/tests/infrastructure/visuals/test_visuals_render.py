import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import pytest

from src.core.config import MathsSettings, VisualsSettings
from src.infrastructure.visuals import (
    ScenePlan,
    VisualFailed,
    render_plot,
    render_scene,
)
from tests.infrastructure.sources.conftest import DockerSandbox, FakeSandbox, started

SANDBOX = Path(__file__).parents[3] / "sandbox"
SETTINGS = VisualsSettings()
MATHS = MathsSettings()
PLAN = ScenePlan.model_validate(
    {
        "objects": [
            {"kind": "maths", "id": "eq", "latex": "x^2", "at": (0, 0)},
            {"kind": "text", "id": "label", "text": "square", "at": (0, 0)},
        ],
        "steps": [{"action": "show", "ids": ["eq", "label"]}],
    }
)
GIF = b"GIF89a frames"


def _scene(**run: Any) -> bytes:
    return json.dumps(
        {"error": "", "frame_width": 14, "frame_height": 8, "frames": [], **run}
    ).encode()


def _frame(**boxes: tuple[float, ...]) -> dict[str, Any]:
    return {"step": 0, "t": 1, "boxes": boxes}


async def test_a_scene_whose_frames_pass_comes_back_drawn_with_its_plan_and_style():
    sandbox = FakeSandbox(
        {
            "result.json": _scene(
                frames=[_frame(eq=(-1, 0, 1, 1), label=(-1, -1, 1, 0))]
            ),
            "scene.gif": GIF,
        }
    )

    assert await render_scene(started(sandbox), PLAN, ".gif", SETTINGS, MATHS) == GIF
    uploaded = {Path(path).name: content for path, content in sandbox.uploaded.items()}
    assert ScenePlan.model_validate_json(uploaded["plan.json"]) == PLAN
    assert uploaded["manim_scene.py"] == (SANDBOX / "manim_scene.py").read_bytes()
    assert (
        uploaded["visuals_style.toml"] == (SANDBOX / "visuals_style.toml").read_bytes()
    )
    assert "python3 manim_scene.py plan.json gif" in sandbox.commands[0]


async def test_a_scene_whose_label_overlaps_another_fails_listing_the_overlap():
    sandbox = FakeSandbox(
        {
            "result.json": _scene(
                frames=[_frame(eq=(-1, -1, 1, 1), label=(0, 0, 2, 2))]
            ),
            "scene.gif": GIF,
        }
    )

    with pytest.raises(VisualFailed) as failed:
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS, MATHS)

    assert str(failed.value) == (
        "The scene fails its checks; change the plan so that no label overlaps "
        "another label or a solid shape and nothing leaves the frame in any frame:\n"
        "- In step 1 (show), 1 s in, label eq (x -1 to 1, y -1 to 1) overlaps label "
        "label (x 0 to 2, y 0 to 2)"
    )
    assert not any("scene.gif" in command for command in sandbox.commands)


async def test_a_scene_the_sandbox_couldnt_draw_fails_with_its_reason():
    sandbox = FakeSandbox(
        {"result.json": _scene(error="`eq` could not be drawn: ValueError: latex")}
    )

    with pytest.raises(VisualFailed, match="^`eq` could not be drawn: ValueError"):
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS, MATHS)


async def test_a_scene_longer_than_the_limit_fails_before_the_sandbox_starts():
    async def unstarted() -> FakeSandbox:
        raise AssertionError("the sandbox started")

    with pytest.raises(VisualFailed, match="^The scene lasts 1 s, longer than 0.5 s$"):
        await render_scene(
            unstarted, PLAN, ".gif", VisualsSettings(max_scene_s=0.5), MATHS
        )


def _maths_plan(*latex: str) -> ScenePlan:
    return ScenePlan.model_validate(
        {
            "objects": [
                {"kind": "maths", "id": f"eq{number}", "latex": each, "at": (0, 0)}
                for number, each in enumerate(latex)
            ],
            "steps": [{"action": "wait"}],
        }
    )


async def _unstarted() -> FakeSandbox:
    raise AssertionError("the sandbox started")


async def test_a_scene_whose_maths_mathjax_cant_render_fails_before_the_sandbox_starts():
    with pytest.raises(VisualFailed) as failed:
        await render_scene(
            _unstarted,
            _maths_plan("x^2", "\\frac{1}{", "\\Reals"),
            ".gif",
            SETTINGS,
            MATHS,
        )

    assert str(failed.value) == (
        "The scene's maths fails its check:\n"
        "- eq1: MathJax can't render \\frac{1}{: Missing close brace\n"
        "- eq2: MathJax can't render \\Reals: Undefined control sequence \\Reals"
    )


@pytest.mark.parametrize(
    ("maths", "reason"),
    [
        (
            MathsSettings(max_chars=3),
            "The LaTeX of eq1 is longer than 3 characters",
        ),
        (
            MathsSettings(max_per_page=1),
            "The scene has 2 maths objects, more than 1",
        ),
    ],
)
async def test_a_scene_with_too_long_or_too_many_maths_fails_before_mathjax_runs(
    monkeypatch: pytest.MonkeyPatch, maths: MathsSettings, reason: str
):
    monkeypatch.setenv("PATH", "")

    with pytest.raises(VisualFailed, match=f"^{re.escape(reason)}$"):
        await render_scene(
            _unstarted, _maths_plan("x", "x^2+1"), ".gif", SETTINGS, maths
        )


async def test_a_scene_whose_maths_mathjax_takes_too_long_on_fails_without_stalling():
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    ticker = asyncio.create_task(tick())
    began = time.monotonic()
    with pytest.raises(
        VisualFailed,
        match=re.escape(
            "MathJax took longer than 0.5 s to render the scene's maths; use fewer "
            "or shorter equations"
        ),
    ):
        await render_scene(
            _unstarted,
            _maths_plan("x+" * 20000),
            ".gif",
            SETTINGS,
            MathsSettings(max_chars=100_000, timeout_s=0.5),
        )
    took = time.monotonic() - began
    ticker.cancel()

    assert took < 2
    assert ticks > 20


@pytest.mark.parametrize(
    "result",
    [
        _scene(frames=[{"step": 1, "t": 0, "boxes": {}}]),
        b"{not json",
    ],
)
async def test_a_scene_whose_answer_cant_be_read_fails(result: bytes):
    sandbox = FakeSandbox({"result.json": result, "scene.gif": GIF})

    with pytest.raises(VisualFailed, match="^The sandbox's answer could not be read$"):
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS, MATHS)


async def test_a_drawing_bigger_than_the_limit_fails():
    sandbox = FakeSandbox({"result.json": _scene(), "scene.gif": b"x" * 1001})

    with pytest.raises(VisualFailed, match="^The drawing is bigger than 1000 bytes$"):
        await render_scene(
            started(sandbox), PLAN, ".gif", VisualsSettings(max_bytes=1000), MATHS
        )


async def test_a_plot_comes_back_drawn_by_its_code():
    sandbox = FakeSandbox({"result.json": b'{"error": ""}', "plot.png": b"PNG"})

    assert (
        await render_plot(started(sandbox), "plt.plot([1, 2])", ".png", SETTINGS)
        == b"PNG"
    )
    uploaded = {Path(path).name: content for path, content in sandbox.uploaded.items()}
    assert uploaded["plot.py"] == b"plt.plot([1, 2])"
    assert (
        uploaded["matplotlib_plot.py"] == (SANDBOX / "matplotlib_plot.py").read_bytes()
    )
    assert "python3 matplotlib_plot.py plot.py plot.png" in sandbox.commands[0]


async def test_a_plot_whose_code_fails_fails_with_the_error():
    sandbox = FakeSandbox(
        {"result.json": b'{"error": "line 2: NameError: name \'y\' is not defined"}'}
    )

    with pytest.raises(VisualFailed) as failed:
        await render_plot(started(sandbox), "plt.plot(y)", ".png", SETTINGS)

    assert str(failed.value) == (
        "The plot's code failed: line 2: NameError: name 'y' is not defined"
    )


VISUALS_CONTAINER = os.environ.get("ZUMI_HARNESS_TEST_VISUALS_CONTAINER", "")
"""A running container with Manim and matplotlib, standing in for the visuals
sandbox"""

needs_visuals = pytest.mark.skipif(
    not VISUALS_CONTAINER,
    reason="ZUMI_HARNESS_TEST_VISUALS_CONTAINER names no container with Manim",
)


@needs_visuals
async def test_manim_finds_a_real_label_overlap_and_draws_the_plan_once_moved_apart():
    sandbox = DockerSandbox(VISUALS_CONTAINER)
    labels: list[dict[str, Any]] = [
        {"kind": "maths", "id": "rule", "latex": "(x^2)' = 2x", "at": (0, 0)},
        {"kind": "text", "id": "label", "text": "power rule", "at": (0, 2)},
    ]
    moving = ScenePlan.model_validate(
        {
            "objects": labels,
            "steps": [
                {"action": "show", "ids": ["rule", "label"]},
                {"action": "move", "id": "label", "to": (0, 0)},
            ],
        }
    )

    with pytest.raises(VisualFailed) as failed:
        await render_scene(started(sandbox), moving, ".gif", SETTINGS, MATHS)

    assert re.search(
        r"^- In step 2 \(move\), 0\.\d+ s in, label label \(x -\d.*\) overlaps "
        r"label rule \(x -\d.*\)$",
        str(failed.value),
        re.MULTILINE,
    )
    apart = moving.model_copy(update={"steps": moving.steps[:1]})
    drawn = await render_scene(started(sandbox), apart, ".gif", SETTINGS, MATHS)
    assert drawn.startswith(b"GIF89a")


@needs_visuals
async def test_manim_names_an_object_it_cant_draw():
    plan = ScenePlan.model_validate(
        {
            "objects": [
                {
                    "kind": "axes",
                    "id": "axes",
                    "at": (0, 0),
                    "x_range": (-1, 1, 1),
                    "y_range": (-1, 1, 1),
                    "width": 4,
                    "height": 4,
                },
                {
                    "kind": "graph",
                    "id": "curve",
                    "axes": "axes",
                    "expression": "cot(x)",
                    "x_range": (-1, 1),
                },
            ],
            "steps": [{"action": "show", "ids": ["axes", "curve"]}],
        }
    )

    with pytest.raises(VisualFailed) as failed:
        await render_scene(
            started(DockerSandbox(VISUALS_CONTAINER)), plan, ".gif", SETTINGS, MATHS
        )

    assert str(failed.value) == (
        "`curve` could not be drawn: NameError: name 'cot' is not defined"
    )


@needs_visuals
@pytest.mark.parametrize(
    ("code", "suffix", "start"),
    [
        ("x = np.linspace(-2, 2)\nplt.plot(x, x**2)", ".png", b"\x89PNG"),
        (
            (
                "from matplotlib.animation import FuncAnimation\n"
                "figure, axes = plt.subplots()\n"
                "(line,) = axes.plot([], [])\n"
                "axes.set_xlim(0, 1)\naxes.set_ylim(0, 1)\n"
                "animation = FuncAnimation(figure, lambda n: line.set_data([0, n / 4], "
                "[0, n / 4]), frames=5)"
            ),
            ".gif",
            b"GIF89a",
        ),
    ],
)
async def test_matplotlib_draws_a_still_plot_and_a_moving_one(
    code: str, suffix: str, start: bytes
):
    drawn = await render_plot(
        started(DockerSandbox(VISUALS_CONTAINER)), code, suffix, SETTINGS
    )

    assert drawn.startswith(start)


@needs_visuals
@pytest.mark.parametrize(
    ("code", "suffix", "error"),
    [
        ("x = 1\nplt.plot(y)", ".png", "line 2: NameError: name 'y' is not defined"),
        (
            "plt.plot([1, 2])",
            ".gif",
            "A .gif needs a matplotlib animation assigned to `animation`",
        ),
        ("x = 1", ".png", "The code drew no plot"),
    ],
)
async def test_matplotlib_says_why_a_plot_failed(code: str, suffix: str, error: str):
    with pytest.raises(VisualFailed) as failed:
        await render_plot(
            started(DockerSandbox(VISUALS_CONTAINER)), code, suffix, SETTINGS
        )

    assert str(failed.value) == f"The plot's code failed: {error}"
