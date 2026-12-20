from pathlib import Path

import pytest
from pydantic import ValidationError

from src.infrastructure.diagrams import (
    DiagramSpec,
    Rendered,
    SpecArrow,
    SpecBox,
    diagram_failures,
)

FIXTURES = Path(__file__).parent / "fixtures"

CITES = "[src_7f3a9c2e81b4:3]"

SPEC = DiagramSpec(
    title="How a request reaches a service",
    boxes=(
        SpecBox(id="user", label="User", cites=CITES),
        SpecBox(id="ingress", label="Ingress", cites=CITES),
        SpecBox(id="service", label="Service", cites=CITES),
    ),
    arrows=(
        SpecArrow(
            id="sends", source="user", target="ingress", label="HTTPS", cites=CITES
        ),
        SpecArrow(id="routes", source="ingress", target="service", cites=CITES),
    ),
)


def _rendered(name: str) -> Rendered:
    """What the draw.io renderer returned for the fixture's XML"""
    return Rendered.model_validate_json((FIXTURES / f"{name}.json").read_text())


def test_a_drawing_that_matches_its_spec_and_lays_out_cleanly_passes():
    assert diagram_failures(SPEC, _rendered("good")) == []


def test_a_box_inside_another_passes_when_the_spec_puts_it_there():
    nested = SPEC.model_copy(
        update={
            "boxes": (
                SpecBox(id="cluster", label="Cluster", cites=CITES),
                SpecBox(id="user", label="User", cites=CITES),
                SpecBox(id="ingress", label="Ingress", cites=CITES, inside="cluster"),
                SpecBox(id="service", label="Service", cites=CITES, inside="cluster"),
            )
        }
    )

    assert diagram_failures(nested, _rendered("nested")) == []
    assert diagram_failures(SPEC, _rendered("nested")) == [
        "The drawing has boxes the spec lacks: cluster.",
        "Box ingress sits inside cluster, not the spec's the page.",
        "Box service sits inside cluster, not the spec's the page.",
    ]


def test_xml_draw_io_cannot_read_fails_to_build():
    assert diagram_failures(SPEC, _rendered("broken")) == [
        "draw.io could not draw it: the XML does not parse."
    ]


def test_a_drawing_whose_ids_labels_or_ends_differ_from_the_spec_fails():
    spec = SPEC.model_copy(
        update={
            "boxes": (
                SpecBox(id="user", label="Browser", cites=CITES),
                *SPEC.boxes[1:],
                SpecBox(id="pod", label="Pod", cites=CITES),
            ),
            "arrows": (
                SpecArrow(
                    id="sends",
                    source="ingress",
                    target="user",
                    label="HTTP",
                    cites=CITES,
                ),
            ),
        }
    )

    assert diagram_failures(spec, _rendered("good")) == [
        "The drawing lacks the spec's boxes: pod.",
        "The drawing has arrows the spec lacks: routes.",
        "Box user shows 'User', not the spec's 'Browser'.",
        "Arrow sends shows 'HTTPS', not the spec's 'HTTP'.",
        "Arrow sends runs from user to ingress, not the spec's ingress to user.",
    ]


def test_boxes_that_partly_overlap_fail():
    assert "Boxes user and ingress partly overlap." in diagram_failures(
        SPEC, _rendered("overlap")
    )


def test_an_arrow_through_a_box_it_does_not_start_or_end_at_fails():
    assert diagram_failures(SPEC, _rendered("cross")) == [
        "Arrow sends crosses box service.",
        "The labels of service and sends overlap.",
        "Arrow sends passes through the label of service.",
        "The label of sends overlaps box service.",
    ]


def test_a_label_over_another_box_or_under_an_arrow_fails():
    assert diagram_failures(SPEC, _rendered("label")) == [
        "The label of ingress overlaps box service.",
        "Arrow routes passes through the label of ingress.",
    ]


def test_a_shape_draw_io_lacks_fails():
    assert diagram_failures(SPEC, _rendered("icon")) == [
        "Cell ingress names mxgraph.kubernetes.no_such_icon, which draw.io's library lacks."
    ]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"boxes": (*SPEC.boxes, SPEC.boxes[0])}, "ids used more than once: user"),
        (
            {"arrows": (SpecArrow(id="a", source="user", target="db", cites=CITES),)},
            "a names boxes the spec lacks: db",
        ),
        (
            {
                "boxes": (SpecBox(id="a", label="A", cites=CITES, inside="a"),),
                "arrows": (),
            },
            "a sits inside itself",
        ),
    ],
)
def test_a_spec_that_contradicts_itself_is_refused(change: dict, reason: str):
    with pytest.raises(ValidationError, match=reason):
        DiagramSpec.model_validate({**SPEC.model_dump(), **change})


def test_a_spec_item_without_a_citation_is_refused():
    with pytest.raises(ValidationError, match="user cites no source lines"):
        SpecBox(id="user", label="User", cites="the docs")
