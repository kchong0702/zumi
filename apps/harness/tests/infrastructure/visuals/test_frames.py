from typing import Any

import pytest

from src.infrastructure.visuals import ScenePlan, SceneRun, frame_failures

PLAN = ScenePlan.model_validate(
    {
        "objects": [
            {"kind": "maths", "id": "eq", "latex": "x^2", "at": (0, 0)},
            {"kind": "text", "id": "label", "text": "square", "at": (3, 0)},
            {"kind": "rectangle", "id": "box", "at": (0, 0), "width": 2, "height": 1},
            {
                "kind": "circle",
                "id": "disc",
                "at": (0, 0),
                "radius": 1,
                "filled": True,
            },
            {"kind": "dot", "id": "point", "at": (0, 0)},
            {"kind": "arrow", "id": "arrow", "start": (0, 0), "end": (1, 0)},
        ],
        "steps": [
            {"action": "show", "ids": ["eq", "label", "box", "arrow"]},
            {"action": "move", "id": "label", "to": (0, 0), "seconds": 2},
        ],
    }
)


def _run(*frames: dict[str, Any]) -> SceneRun:
    return SceneRun.model_validate(
        {"error": "", "frame_width": 14, "frame_height": 8, "frames": frames}
    )


def test_a_label_moving_onto_another_fails_once_at_the_first_frame_it_overlaps():
    run = _run(
        {"step": 1, "t": 0, "boxes": {"eq": (-1, -1, 1, 1), "label": (2, -1, 4, 1)}},
        {
            "step": 1,
            "t": 0.6,
            "boxes": {"eq": (-1, -1, 1, 1), "label": (0.5, -1, 2.5, 1)},
        },
        {"step": 1, "t": 2, "boxes": {"eq": (-1, -1, 1, 1), "label": (-1, -1, 1, 1)}},
    )

    assert frame_failures(PLAN, run) == [
        (
            "In step 2 (move), 0.6 s in, label eq (x -1 to 1, y -1 to 1) overlaps label "
            "label (x 0.5 to 2.5, y -1 to 1)"
        )
    ]


@pytest.mark.parametrize(
    ("shape", "fails"),
    [("disc", True), ("point", True), ("box", False), ("arrow", False)],
)
def test_a_label_over_a_shape_fails_only_when_the_shape_is_solid(
    shape: str, fails: bool
):
    run = _run(
        {"step": 0, "t": 1, "boxes": {"eq": (-1, -1, 1, 1), shape: (0, 0, 2, 2)}}
    )

    assert bool(frame_failures(PLAN, run)) is fails


def test_solid_shapes_may_overlap_each_other():
    run = _run(
        {"step": 0, "t": 1, "boxes": {"disc": (-1, -1, 1, 1), "point": (0, 0, 1, 1)}}
    )

    assert frame_failures(PLAN, run) == []


def test_labels_that_only_touch_pass():
    run = _run(
        {"step": 0, "t": 1, "boxes": {"eq": (-1, -1, 1, 1), "label": (1, -1, 3, 1)}}
    )

    assert frame_failures(PLAN, run) == []


def test_anything_that_leaves_the_frame_fails():
    run = _run(
        {"step": 0, "t": 0.5, "boxes": {"arrow": (6, 0, 7, 0.1)}},
        {
            "step": 0,
            "t": 1,
            "boxes": {"arrow": (6.5, 0, 7.5, 0.1), "label": (-1, 3, 1, 4.25)},
        },
        {"step": 1, "t": 0, "boxes": {"arrow": (6.5, 0, 7.5, 0.1)}},
    )

    assert frame_failures(PLAN, run) == [
        (
            "In step 1 (show), 1 s in, arrow (x 6.5 to 7.5, y 0 to 0.1) leaves the frame "
            "(x -7 to 7, y -4 to 4)"
        ),
        (
            "In step 1 (show), 1 s in, label (x -1 to 1, y 3 to 4.25) leaves the frame "
            "(x -7 to 7, y -4 to 4)"
        ),
    ]
