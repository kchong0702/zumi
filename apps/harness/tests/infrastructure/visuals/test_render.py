import json
from pathlib import Path
from typing import Any

import pytest

from src.core.config import VisualsSettings
from src.infrastructure.visuals import (
    ScenePlan,
    VisualFailed,
    render_plot,
    render_scene,
)
from tests.infrastructure.sources.conftest import FakeSandbox, started

SANDBOX = Path(__file__).parents[3] / "sandbox"
SETTINGS = VisualsSettings()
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

    assert await render_scene(started(sandbox), PLAN, ".gif", SETTINGS) == GIF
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
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS)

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
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS)


async def test_a_scene_longer_than_the_limit_fails_before_the_sandbox_starts():
    async def unstarted() -> FakeSandbox:
        raise AssertionError("the sandbox started")

    with pytest.raises(VisualFailed, match="^The scene lasts 1 s, longer than 0.5 s$"):
        await render_scene(unstarted, PLAN, ".gif", VisualsSettings(max_scene_s=0.5))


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
        await render_scene(started(sandbox), PLAN, ".gif", SETTINGS)


async def test_a_drawing_bigger_than_the_limit_fails():
    sandbox = FakeSandbox({"result.json": _scene(), "scene.gif": b"x" * 1001})

    with pytest.raises(VisualFailed, match="^The drawing is bigger than 1000 bytes$"):
        await render_scene(
            started(sandbox), PLAN, ".gif", VisualsSettings(max_bytes=1000)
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
