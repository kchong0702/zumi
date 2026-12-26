from collections.abc import Iterable, Mapping
from itertools import combinations, pairwise

from src.infrastructure.diagrams.schemas import DiagramSpec, Rect, Rendered


def _overlap(a: Rect, b: Rect) -> float:
    """The area a and b share"""
    width = min(a.x + a.width, b.x + b.width) - max(a.x, b.x)
    height = min(a.y + a.height, b.y + b.height) - max(a.y, b.y)
    return max(width, 0) * max(height, 0)


def _holds(outer: Rect, inner: Rect) -> bool:
    """Whether inner lies wholly within outer"""
    return (
        outer.x <= inner.x
        and outer.y <= inner.y
        and inner.x + inner.width <= outer.x + outer.width
        and inner.y + inner.height <= outer.y + outer.height
    )


def _crosses(start: tuple[float, float], end: tuple[float, float], rect: Rect) -> bool:
    """Whether the segment from start to end runs through rect's inside, not only
    along or onto its edge"""
    low, high = 0.0, 1.0
    for origin, delta, first, last in (
        (start[0], end[0] - start[0], rect.x, rect.x + rect.width),
        (start[1], end[1] - start[1], rect.y, rect.y + rect.height),
    ):
        if delta == 0:
            if not first < origin < last:
                return False
            continue
        enter, leave = sorted(((first - origin) / delta, (last - origin) / delta))
        low, high = max(low, enter), min(high, leave)
    if low >= high:
        return False
    middle = (low + high) / 2
    x = start[0] + (end[0] - start[0]) * middle
    y = start[1] + (end[1] - start[1]) * middle
    return rect.x < x < rect.x + rect.width and rect.y < y < rect.y + rect.height


def _path_crosses(points: Iterable[tuple[float, float]], rect: Rect) -> bool:
    """Whether any segment of the path runs through rect's inside"""
    return any(_crosses(start, end, rect) for start, end in pairwise(points))


def _ancestors(cell: str | None, parents: Mapping[str, str | None]) -> set[str]:
    """The cells cell sits inside, at any depth"""
    found: set[str] = set()
    while cell is not None and cell not in found:
        found.add(cell)
        cell = parents.get(cell)
    return found


def _collapsed(text: str) -> str:
    """text with its runs of spaces and line breaks as one space"""
    return " ".join(text.split())


def _matches_spec(spec: DiagramSpec, rendered: Rendered) -> list[str]:
    """Where the drawing's ids, labels, containers and arrow ends differ from spec"""
    failures = []
    labels = {label.id: _collapsed(label.text) for label in rendered.labels}
    for kind, wanted, drawn in (
        ("boxes", {box.id for box in spec.boxes}, {box.id for box in rendered.boxes}),
        (
            "arrows",
            {arrow.id for arrow in spec.arrows},
            {arrow.id for arrow in rendered.arrows},
        ),
    ):
        if missing := sorted(wanted - drawn):
            failures.append(
                f"The drawing lacks the spec's {kind}: {', '.join(missing)}."
            )
        if extra := sorted(drawn - wanted):
            failures.append(
                f"The drawing has {kind} the spec lacks: {', '.join(extra)}."
            )
    boxes = {box.id: box for box in rendered.boxes}
    for box in spec.boxes:
        if (drawn := boxes.get(box.id)) is None:
            continue
        if labels.get(box.id, "") != _collapsed(box.label):
            failures.append(
                f"Box {box.id} shows {labels.get(box.id, '')!r}, not the spec's {box.label!r}."
            )
        if drawn.parent != box.inside:
            failures.append(
                f"Box {box.id} sits inside {drawn.parent or 'the page'}, not the spec's"
                f" {box.inside or 'the page'}."
            )
    arrows = {arrow.id: arrow for arrow in rendered.arrows}
    for arrow in spec.arrows:
        if (drawn := arrows.get(arrow.id)) is None:
            continue
        if labels.get(arrow.id, "") != _collapsed(arrow.label):
            failures.append(
                f"Arrow {arrow.id} shows {labels.get(arrow.id, '')!r}, not the spec's"
                f" {arrow.label!r}."
            )
        if (drawn.source, drawn.target) != (arrow.source, arrow.target):
            failures.append(
                f"Arrow {arrow.id} runs from {drawn.source} to {drawn.target}, not the"
                f" spec's {arrow.source} to {arrow.target}."
            )
    return failures


def _layout(rendered: Rendered) -> list[str]:
    """Shapes draw.io lacks, boxes that partly overlap, arrows through boxes, and
    labels that overlap labels, boxes or arrows"""
    failures = [
        f"Cell {shape.id} names {shape.name}, which draw.io's library lacks."
        for shape in rendered.unknown_shapes
    ]
    parents = {cell.id: cell.parent for cell in (*rendered.boxes, *rendered.arrows)}
    for a, b in combinations(rendered.boxes, 2):
        if (
            a.parent == b.parent
            and _overlap(a, b) > 0
            and not _holds(a, b)
            and not _holds(b, a)
        ):
            failures.append(f"Boxes {a.id} and {b.id} partly overlap.")
    for arrow in rendered.arrows:
        ends = _ancestors(arrow.source, parents) | _ancestors(arrow.target, parents)
        failures.extend(
            f"Arrow {arrow.id} crosses box {box.id}."
            for box in rendered.boxes
            if box.id not in ends and _path_crosses(arrow.points, box)
        )
    for a, b in combinations(rendered.labels, 2):
        if any(_overlap(x, y) > 0 for x in a.rects for y in b.rects):
            failures.append(f"The labels of {a.id} and {b.id} overlap.")
    for label in rendered.labels:
        owners = _ancestors(label.id, parents)
        failures.extend(
            f"The label of {label.id} overlaps box {box.id}."
            for box in rendered.boxes
            if box.id not in owners
            and any(_overlap(rect, box) > 0 for rect in label.rects)
        )
        failures.extend(
            f"Arrow {arrow.id} passes through the label of {label.id}."
            for arrow in rendered.arrows
            if arrow.id != label.id
            and any(_path_crosses(arrow.points, rect) for rect in label.rects)
        )
    return failures


def diagram_failures(spec: DiagramSpec, rendered: Rendered) -> list[str]:
    """Why the drawing fails: it didn't build, it differs from spec, or its layout
    overlaps or crosses; empty when it passes"""
    if rendered.error is not None:
        return [f"draw.io could not draw it: {rendered.error}."]
    return [*_matches_spec(spec, rendered), *_layout(rendered)]
