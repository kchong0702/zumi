from xml.etree.ElementTree import fromstring

from src.infrastructure.diagrams import DiagramSpec, Rendered, SpecBox, diagram_failures
from src.infrastructure.diagrams.fallbacks import (
    dot_source,
    drawio_from_layout,
    mermaid_block,
)
from tests.infrastructure.diagrams.conftest import FIXTURES
from tests.infrastructure.diagrams.test_diagram_checks import CITES, SPEC


def test_graphviz_s_layout_becomes_draw_io_xml_with_the_spec_s_ids_and_labels():
    xml = fromstring(
        drawio_from_layout(SPEC, (FIXTURES / "graphviz.json").read_bytes())
    )

    cells = {cell.get("id"): cell for cell in xml.iter("mxCell")}
    assert cells["ingress"].get("value") == "Ingress"
    assert cells["ingress"].find("mxGeometry").attrib == {
        "as": "geometry",
        "x": "186.2",
        "y": "0.0",
        "width": "80.7",
        "height": "43.8",
    }
    assert (cells["sends"].get("source"), cells["sends"].get("target")) == (
        "user",
        "ingress",
    )


def test_the_graphviz_layout_as_draw_io_drew_it_passes_every_check():
    drawn = Rendered.model_validate_json((FIXTURES / "graphviz-drawn.json").read_text())

    assert diagram_failures(SPEC, drawn) == []


def test_the_dot_graph_names_nodes_and_edges_by_spec_id_and_quotes_labels():
    spec = SPEC.model_copy(
        update={
            "boxes": (*SPEC.boxes[:2], SpecBox(id="node", label='A "B"', cites=CITES))
        }
    )
    spec = DiagramSpec.model_validate(
        {
            **spec.model_dump(),
            "arrows": [{**SPEC.arrows[1].model_dump(), "target": "node"}],
        }
    )

    dot = dot_source(spec)

    assert '"node" [label="A \\"B\\""];' in dot
    assert '"ingress" -> "node" [id="routes", label=""];' in dot


def test_the_mermaid_fallback_draws_boxes_inside_others_as_subgraphs():
    spec = SPEC.model_copy(
        update={
            "boxes": (
                SpecBox(id="cluster", label="Cluster 50%", cites=CITES),
                SpecBox(id="user", label='The "user"', cites=CITES),
                SpecBox(id="ingress", label="Ingress", cites=CITES, inside="cluster"),
                SpecBox(id="service", label="Service", cites=CITES, inside="cluster"),
            )
        }
    )

    assert mermaid_block(spec).splitlines() == (
        [
            "```mermaid",
            "flowchart LR",
            '  subgraph n_cluster["Cluster 50#37;"]',
            '    n_ingress["Ingress"]',
            '    n_service["Service"]',
            "  end",
            '  n_user["The #quot;user#quot;"]',
            '  n_user -->|"HTTPS"| n_ingress',
            "  n_ingress --> n_service",
            "```",
        ]
    )
