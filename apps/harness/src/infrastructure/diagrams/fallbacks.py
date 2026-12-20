import json
from xml.etree.ElementTree import Element, SubElement, tostring

from src.infrastructure.diagrams.schemas import DiagramSpec

BOX_STYLE = "rounded=1;whiteSpace=wrap;html=1;"
"""The draw.io style of a box Graphviz laid out"""

ARROW_STYLE = "html=1;rounded=0;"
"""The draw.io style of an arrow Graphviz laid out"""


def _quoted(text: str) -> str:
    """text as a double-quoted DOT string"""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def dot_source(spec: DiagramSpec) -> str:
    """spec as a Graphviz graph laid out left to right, one node per box and one edge
    per arrow, both named by their spec ids"""
    lines = [
        "digraph diagram {",
        "  graph [rankdir=LR, nodesep=0.6, ranksep=1.2];",
        '  node [shape=box, fontname="Helvetica", fontsize=12, margin="0.3,0.2"];',
        '  edge [fontname="Helvetica", fontsize=11];',
        *(f"  {_quoted(box.id)} [label={_quoted(box.label)}];" for box in spec.boxes),
        *(
            f"  {_quoted(arrow.source)} -> {_quoted(arrow.target)}"
            f" [id={_quoted(arrow.id)}, label={_quoted(arrow.label)}];"
            for arrow in spec.arrows
        ),
        "}",
    ]
    return "\n".join(lines)


def drawio_from_layout(spec: DiagramSpec, layout: bytes) -> str:
    """spec as draw.io XML, each box where Graphviz's JSON layout put its node and each
    arrow along its edge's path, keeping the spec's ids"""
    graph = json.loads(layout)
    height = float(graph["bb"].split(",")[3])
    nodes = {node["name"]: node for node in graph.get("objects", [])}
    edges = {edge["id"]: edge for edge in graph.get("edges", [])}
    model = Element("mxGraphModel")
    root = SubElement(model, "root")
    SubElement(root, "mxCell", id="0")
    SubElement(root, "mxCell", id="1", parent="0")
    for box in spec.boxes:
        node = nodes[box.id]
        x, y = (float(value) for value in node["pos"].split(","))
        width, tall = float(node["width"]) * 72, float(node["height"]) * 72
        cell = SubElement(
            root,
            "mxCell",
            id=box.id,
            value=box.label,
            style=BOX_STYLE,
            vertex="1",
            parent="1",
        )
        SubElement(
            cell,
            "mxGeometry",
            {"as": "geometry"},
            x=str(round(x - width / 2, 2)),
            y=str(round(height - y - tall / 2, 2)),
            width=str(round(width, 2)),
            height=str(round(tall, 2)),
        )
    for arrow in spec.arrows:
        points = [
            part.split(",")
            for part in edges[arrow.id]["pos"].split()
            if not part.startswith(("s,", "e,"))
        ]
        cell = SubElement(
            root,
            "mxCell",
            id=arrow.id,
            value=arrow.label,
            style=ARROW_STYLE,
            edge="1",
            parent="1",
            source=arrow.source,
            target=arrow.target,
        )
        geometry = SubElement(cell, "mxGeometry", {"as": "geometry"}, relative="1")
        waypoints = SubElement(geometry, "Array", {"as": "points"})
        for x, y in points[3:-1:3]:
            SubElement(
                waypoints,
                "mxPoint",
                x=str(round(float(x), 2)),
                y=str(round(height - float(y), 2)),
            )
    return tostring(model, encoding="unicode")


def _mermaid_text(text: str) -> str:
    """text as a quoted Mermaid label, its quotes and percent signs as entities"""
    return (
        '"' + text.replace('"', "#quot;").replace("%", "#37;").replace("\n", " ") + '"'
    )


def _mermaid_boxes(spec: DiagramSpec, outer: str | None, depth: int) -> list[str]:
    """The Mermaid lines of the boxes directly inside outer, a box that holds others
    as a subgraph of them"""
    holders = {box.inside for box in spec.boxes}
    lines = []
    indent = "  " * depth
    for box in spec.boxes:
        if box.inside != outer:
            continue
        if box.id in holders:
            lines.append(f"{indent}subgraph n_{box.id}[{_mermaid_text(box.label)}]")
            lines.extend(_mermaid_boxes(spec, box.id, depth + 1))
            lines.append(f"{indent}end")
        else:
            lines.append(f"{indent}n_{box.id}[{_mermaid_text(box.label)}]")
    return lines


def mermaid_block(spec: DiagramSpec) -> str:
    """spec as a Mermaid flowchart in a mermaid code block"""
    arrows = [
        f"  n_{arrow.source} -->|{_mermaid_text(arrow.label)}| n_{arrow.target}"
        if arrow.label
        else f"  n_{arrow.source} --> n_{arrow.target}"
        for arrow in spec.arrows
    ]
    return "\n".join(
        ["```mermaid", "flowchart LR", *_mermaid_boxes(spec, None, 1), *arrows, "```"]
    )
