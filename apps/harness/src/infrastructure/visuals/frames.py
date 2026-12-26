from itertools import combinations

from src.infrastructure.visuals.schemas import (
    Box,
    CircleObject,
    DotObject,
    MathsObject,
    RectangleObject,
    ScenePlan,
    SceneRun,
    TextObject,
)


def _number(value: float) -> str:
    """value to two decimals, without trailing zeros"""
    return f"{round(value, 2):g}"


def _shown(box: Box) -> str:
    """box in words"""
    left, bottom, right, top = (_number(edge) for edge in box)
    return f"x {left} to {right}, y {bottom} to {top}"


def frame_failures(plan: ScenePlan, run: SceneRun) -> list[str]:
    """Each object that leaves the frame and each label that overlaps another label or
    a solid shape, in any frame of run, at the first frame it does"""
    labels = {
        thing.id
        for thing in plan.objects
        if isinstance(thing, TextObject | MathsObject)
    }
    solid = {
        thing.id
        for thing in plan.objects
        if isinstance(thing, DotObject)
        or (isinstance(thing, CircleObject | RectangleObject) and thing.filled)
    }
    half_width, half_height = run.frame_width / 2, run.frame_height / 2
    found: dict[tuple[str, ...], str] = {}
    for frame in run.frames:
        when = (
            f"In step {frame.step + 1} ({plan.steps[frame.step].action}), "
            f"{_number(frame.t)} s in"
        )
        for name, box in frame.boxes.items():
            left, bottom, right, top = box
            if (
                left < -half_width
                or right > half_width
                or bottom < -half_height
                or top > half_height
            ):
                found.setdefault(
                    (name,),
                    f"{when}, {name} ({_shown(box)}) leaves the frame "
                    f"({_shown((-half_width, -half_height, half_width, half_height))})",
                )
        for first, second in combinations(sorted(frame.boxes), 2):
            if not (
                (first in labels and second in labels | solid)
                or (second in labels and first in solid)
            ):
                continue
            a, b = frame.boxes[first], frame.boxes[second]
            if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                found.setdefault(
                    (first, second),
                    f"{when}, {'label' if first in labels else 'solid shape'} "
                    f"{first} ({_shown(a)}) overlaps "
                    f"{'label' if second in labels else 'solid shape'} {second} "
                    f"({_shown(b)})",
                )
    return list(found.values())
