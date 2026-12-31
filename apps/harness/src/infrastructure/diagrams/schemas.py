from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.infrastructure.sources import claims

ItemId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")]
"""A spec item's id: a letter, then letters, digits and underscores"""


class SpecBox(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: ItemId
    """The box's id, which its draw.io cell keeps"""

    label: str = Field(min_length=1)
    """The text the box shows"""

    cites: str
    """The source lines the box rests on, as [src_7f3a9c2e81b4:12]"""

    inside: ItemId | None = None
    """The box this box sits inside, such as a cluster holding a pod"""

    @model_validator(mode="after")
    def _cited(self) -> Self:
        """Refuses a box without a citation"""
        if not any(claim.citations for claim in claims(self.cites)):
            raise ValueError(f"{self.id} cites no source lines")
        return self


class SpecArrow(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: ItemId
    """The arrow's id, which its draw.io cell keeps"""

    source: ItemId
    """The box the arrow starts at"""

    target: ItemId
    """The box the arrow ends at"""

    label: str = ""
    """The text on the arrow, none when empty"""

    cites: str
    """The source lines the arrow rests on, as [src_7f3a9c2e81b4:12]"""

    @model_validator(mode="after")
    def _cited(self) -> Self:
        """Refuses an arrow without a citation"""
        if not any(claim.citations for claim in claims(self.cites)):
            raise ValueError(f"{self.id} cites no source lines")
        return self


class DiagramSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    title: str = Field(min_length=1)
    """What the diagram shows"""

    boxes: tuple[SpecBox, ...] = Field(min_length=1)
    """Every box the diagram holds"""

    arrows: tuple[SpecArrow, ...] = ()
    """Every arrow the diagram holds"""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Refuses repeated ids, an arrow or box naming a box the spec lacks, and a box
        inside itself"""
        ids = [item.id for item in (*self.boxes, *self.arrows)]
        if repeated := sorted({id for id in ids if ids.count(id) > 1}):
            raise ValueError(f"ids used more than once: {', '.join(repeated)}")
        boxes = {box.id: box for box in self.boxes}
        for arrow in self.arrows:
            if missing := [
                end for end in (arrow.source, arrow.target) if end not in boxes
            ]:
                raise ValueError(
                    f"{arrow.id} names boxes the spec lacks: {', '.join(missing)}"
                )
        for box in self.boxes:
            seen = {box.id}
            outer = box.inside
            while outer is not None:
                if outer not in boxes:
                    raise ValueError(
                        f"{box.id} sits inside {outer}, which the spec lacks"
                    )
                if outer in seen:
                    raise ValueError(f"{box.id} sits inside itself")
                seen.add(outer)
                outer = boxes[outer].inside
        return self


class Rect(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    x: float
    """Left edge, in the diagram's pixels"""

    y: float
    """Top edge, in the diagram's pixels"""

    width: float
    """Width, in the diagram's pixels"""

    height: float
    """Height, in the diagram's pixels"""


class RenderedBox(Rect):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The cell's id"""

    parent: str | None
    """The cell it sits inside, None on the page itself"""


class RenderedArrow(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The cell's id"""

    parent: str | None
    """The cell it sits inside, None on the page itself"""

    source: str | None
    """The cell it starts at, None when it starts at no cell"""

    target: str | None
    """The cell it ends at, None when it ends at no cell"""

    points: tuple[tuple[float, float], ...]
    """The path draw.io routed it along, from its start to its end"""


class RenderedLabel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The cell the label belongs to"""

    text: str
    """The label's text as shown, its spaces and line breaks collapsed"""

    rects: tuple[Rect, ...]
    """Where each line of its text sits, as Chromium laid it out"""


class UnknownShape(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: str
    """The cell whose style names it"""

    name: str
    """The shape or icon name draw.io's library lacks"""


class Rendered(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    error: str | None
    """Why draw.io could not draw the XML, None when it drew it"""

    svg: str
    """The drawing as a .drawio.svg, the diagram's XML embedded in it"""

    png: str
    """The drawing as a base64 PNG, for the diagrammer to look at"""

    boxes: tuple[RenderedBox, ...]
    """Every box as drawn"""

    arrows: tuple[RenderedArrow, ...]
    """Every arrow as drawn"""

    labels: tuple[RenderedLabel, ...]
    """Every label as Chromium laid it out"""

    unknown_shapes: tuple[UnknownShape, ...]
    """Every shape and icon a cell names that draw.io's library lacks"""
