import re
from typing import Any

import pytest
from pydantic import ValidationError

from src.infrastructure.visuals import ScenePlan

OBJECTS: list[dict[str, Any]] = [
    {"kind": "maths", "id": "before", "latex": "(x^2)'", "at": (0, 2)},
    {"kind": "maths", "id": "after", "latex": "2x", "at": (0, 2)},
    {"kind": "text", "id": "note", "text": "slope", "at": (3, 2)},
    {
        "kind": "axes",
        "id": "axes",
        "at": (0, -1),
        "x_range": (-2, 2, 1),
        "y_range": (0, 4, 1),
        "width": 6,
        "height": 3,
    },
    {
        "kind": "graph",
        "id": "parabola",
        "axes": "axes",
        "expression": "x**2",
        "x_range": (-2, 2),
    },
    {"kind": "dot", "id": "point", "at": (1, 0)},
]


def _plan(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"objects": OBJECTS, "steps": list(steps)}


def test_a_plan_whose_steps_act_on_shown_objects_passes():
    plan = ScenePlan.model_validate(
        _plan(
            {"action": "show", "ids": ["before", "axes", "parabola"]},
            {"action": "transform", "id": "before", "into": "after"},
            {"action": "show", "ids": ["before", "point"], "seconds": 0.5},
            {"action": "move", "id": "point", "to": (-1, 0)},
            {"action": "highlight", "id": "after"},
            {"action": "hide", "ids": ["point"]},
            {"action": "wait", "seconds": 2},
        )
    )

    assert [step.seconds for step in plan.steps] == [1, 1, 0.5, 1, 1, 1, 2]


@pytest.mark.parametrize(
    ("objects", "steps", "reason"),
    [
        (
            [*OBJECTS, {"kind": "dot", "id": "point", "at": (0, 0)}],
            [{"action": "wait"}],
            "Two objects have the id point",
        ),
        (
            [OBJECTS[4], OBJECTS[3]],
            [{"action": "wait"}],
            "Graph parabola is on axes, which is no axes listed before it",
        ),
        (
            OBJECTS,
            [{"action": "show", "ids": ["nothing"]}],
            "Step 1 names nothing, which is no object",
        ),
        (
            OBJECTS,
            [{"action": "show", "ids": ["note"]}, {"action": "show", "ids": ["note"]}],
            "Step 2 shows note, which is showing",
        ),
        (
            OBJECTS,
            [{"action": "show", "ids": ["note", "note"]}],
            "Step 1 names an object twice",
        ),
        (
            OBJECTS,
            [{"action": "move", "id": "note", "to": (0, 0)}],
            "Step 1 acts on note, which isn't showing",
        ),
        (
            OBJECTS,
            [
                {"action": "show", "ids": ["note"]},
                {"action": "hide", "ids": ["note"]},
                {"action": "highlight", "id": "note"},
            ],
            "Step 3 acts on note, which isn't showing",
        ),
        (
            OBJECTS,
            [{"action": "show", "ids": ["parabola"]}],
            "Step 1 shows graph parabola without its axes axes",
        ),
        (
            OBJECTS,
            [
                {"action": "show", "ids": ["before", "after"]},
                {"action": "transform", "id": "before", "into": "after"},
            ],
            "Step 2 shows after, which is showing",
        ),
        (
            OBJECTS,
            [
                {"action": "show", "ids": ["before"]},
                {"action": "transform", "id": "before", "into": "after"},
                {"action": "highlight", "id": "before"},
            ],
            "Step 3 acts on before, which isn't showing",
        ),
    ],
)
def test_a_plan_out_of_order_fails_naming_the_step(
    objects: list[dict[str, Any]], steps: list[dict[str, Any]], reason: str
):
    with pytest.raises(ValidationError, match=re.escape(f"Value error, {reason} [")):
        ScenePlan.model_validate({"objects": objects, "steps": steps})


@pytest.mark.parametrize(
    "objects",
    [
        [{**OBJECTS[0], "id": "has space"}],
        [{**OBJECTS[0], "colour": "pink"}],
        [{**OBJECTS[0], "shape": "round"}],
        [{"kind": "circle", "id": "c", "at": (0, 0), "radius": 0}],
        [{**OBJECTS[0], "latex": "\\frac{1}{"}],
    ],
)
def test_an_object_outside_the_schema_fails(objects: list[dict[str, Any]]):
    with pytest.raises(ValidationError):
        ScenePlan.model_validate({"objects": objects, "steps": [{"action": "wait"}]})


def test_maths_mathjax_cant_render_fails_with_mathjaxs_reason():
    with pytest.raises(
        ValidationError,
        match=re.escape(
            "MathJax can't render \\foo x: Undefined control sequence \\foo"
        ),
    ):
        ScenePlan.model_validate(
            {
                "objects": [{**OBJECTS[0], "latex": "\\foo x"}],
                "steps": [{"action": "wait"}],
            }
        )
