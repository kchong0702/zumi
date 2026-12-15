from typing import Annotated, Literal, Self

import pykatex
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Point = tuple[float, float]
"""A point in the scene, x then y, with 0, 0 at its centre"""

Colour = Literal["text", "accent", "highlight", "positive", "negative", "muted"]
"""A colour of the style file, by its role"""

Size = Literal["small", "normal", "large"]
"""A font size of the style file"""

Name = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]*$")]
"""An object's id: a letter, then letters, digits, _ and -"""


class TextObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["text"]
    """Plain text, a label"""

    id: Name
    """The object's id, which steps name it by"""

    text: str = Field(min_length=1)
    """The text"""

    at: Point
    """Where the text's centre is"""

    size: Size = "normal"
    """The font size"""

    colour: Colour = "text"
    """The text's colour"""


class MathsObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["maths"]
    """An equation, a label"""

    id: Name
    """The object's id, which steps name it by"""

    latex: str = Field(min_length=1)
    """The equation as LaTeX maths, without $ signs"""

    at: Point
    """Where the equation's centre is"""

    size: Size = "normal"
    """The font size"""

    colour: Colour = "text"
    """The equation's colour"""

    @field_validator("latex")
    @classmethod
    def _renders(cls, latex: str) -> str:
        """Refuses LaTeX that KaTeX, strict about LaTeX, can't render"""
        try:
            pykatex.renderToString(
                latex, displayMode=True, throwOnError=True, strict=pykatex.STRICT_ERROR
            )
        except pykatex.ParseError as error:
            raise ValueError(f"KaTeX can't render {latex}: {error}") from error
        return latex


class CircleObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["circle"]
    """A circle"""

    id: Name
    """The object's id, which steps name it by"""

    at: Point
    """Where the circle's centre is"""

    radius: float = Field(gt=0)
    """The circle's radius"""

    filled: bool = False
    """Whether the circle is filled, which makes it a solid shape"""

    colour: Colour = "accent"
    """The circle's colour"""


class RectangleObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["rectangle"]
    """A rectangle"""

    id: Name
    """The object's id, which steps name it by"""

    at: Point
    """Where the rectangle's centre is"""

    width: float = Field(gt=0)
    """The rectangle's width"""

    height: float = Field(gt=0)
    """The rectangle's height"""

    filled: bool = False
    """Whether the rectangle is filled, which makes it a solid shape"""

    colour: Colour = "accent"
    """The rectangle's colour"""


class DotObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["dot"]
    """A dot, a solid shape"""

    id: Name
    """The object's id, which steps name it by"""

    at: Point
    """Where the dot is"""

    colour: Colour = "highlight"
    """The dot's colour"""


class LineObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["arrow", "line"]
    """An arrow, with its tip at end, or a line"""

    id: Name
    """The object's id, which steps name it by"""

    start: Point
    """Where it starts"""

    end: Point
    """Where it ends"""

    colour: Colour = "text"
    """Its colour"""


class AxesObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["axes"]
    """An x and a y axis with ticks and no numbers, which graphs are drawn on"""

    id: Name
    """The object's id, which steps and graphs name it by"""

    at: Point
    """Where the axes' centre is"""

    x_range: tuple[float, float, float]
    """The x axis's lowest and highest value and the step between its ticks"""

    y_range: tuple[float, float, float]
    """The y axis's lowest and highest value and the step between its ticks"""

    width: float = Field(gt=0)
    """The x axis's length in the scene"""

    height: float = Field(gt=0)
    """The y axis's length in the scene"""

    colour: Colour = "muted"
    """The axes' colour"""


class GraphObject(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["graph"]
    """The graph of a function of x on axes"""

    id: Name
    """The object's id, which steps name it by"""

    axes: Name
    """The id of the axes it is drawn on, which must show before it"""

    expression: str = Field(min_length=1)
    """The function as a Python expression in x, such as x**2 or sin(x); it may use
    sin, cos, tan, arcsin, arccos, arctan, sinh, cosh, tanh, exp, log, log2, log10,
    sqrt, abs, pi and e"""

    x_range: tuple[float, float]
    """The lowest and highest x it is drawn from and to"""

    colour: Colour = "accent"
    """The graph's colour"""


SceneObject = Annotated[
    TextObject
    | MathsObject
    | CircleObject
    | RectangleObject
    | DotObject
    | LineObject
    | AxesObject
    | GraphObject,
    Field(discriminator="kind"),
]
"""Something a scene can show"""


class ShowStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["show"]
    """Writes text and equations, fades dots in and draws everything else"""

    ids: tuple[Name, ...] = Field(min_length=1)
    """The objects to show, which must not be showing"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


class HideStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["hide"]
    """Fades objects out"""

    ids: tuple[Name, ...] = Field(min_length=1)
    """The objects to hide, which must be showing"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


class MoveStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["move"]
    """Moves an object's centre in a straight line"""

    id: Name
    """The object to move, which must be showing"""

    to: Point
    """Where its centre ends"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


class TransformStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["transform"]
    """Morphs one object into another, which replaces it"""

    id: Name
    """The object to morph, which must be showing"""

    into: Name
    """The object it becomes, which must not be showing"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


class HighlightStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["highlight"]
    """Briefly enlarges an object to 1.2 times its size and colours it, then puts it
    back"""

    id: Name
    """The object to highlight, which must be showing"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


class WaitStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    action: Literal["wait"]
    """Holds the scene still"""

    seconds: float = Field(default=1, gt=0)
    """How long the step takes"""


Step = Annotated[
    ShowStep | HideStep | MoveStep | TransformStep | HighlightStep | WaitStep,
    Field(discriminator="action"),
]
"""One step of a scene"""


class ScenePlan(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    objects: tuple[SceneObject, ...] = Field(min_length=1)
    """Everything the scene can show, none showing at first"""

    steps: tuple[Step, ...] = Field(min_length=1)
    """What the scene does, in order"""

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        """Refuses ids that repeat or name no object, graphs on no axes, and steps that
        show what is showing or act on what isn't"""
        kinds: dict[str, str] = {}
        axes: dict[str, str] = {}
        for thing in self.objects:
            if thing.id in kinds:
                raise ValueError(f"Two objects have the id {thing.id}")
            if isinstance(thing, GraphObject):
                if kinds.get(thing.axes) != "axes":
                    raise ValueError(
                        f"Graph {thing.id} is on {thing.axes}, which is no axes listed "
                        "before it"
                    )
                axes[thing.id] = thing.axes
            kinds[thing.id] = thing.kind
        showing: set[str] = set()
        for number, step in enumerate(self.steps, 1):
            shows: tuple[str, ...] = ()
            uses: tuple[str, ...] = ()
            match step:
                case ShowStep():
                    shows = step.ids
                case HideStep():
                    uses = step.ids
                case TransformStep():
                    shows, uses = (step.into,), (step.id,)
                case MoveStep() | HighlightStep():
                    uses = (step.id,)
            if len({*shows, *uses}) < len(shows) + len(uses):
                raise ValueError(f"Step {number} names an object twice")
            for name in (*shows, *uses):
                if name not in kinds:
                    raise ValueError(f"Step {number} names {name}, which is no object")
            for name in shows:
                if name in showing:
                    raise ValueError(f"Step {number} shows {name}, which is showing")
                if name in axes and axes[name] not in showing | set(shows):
                    raise ValueError(
                        f"Step {number} shows graph {name} without its axes "
                        f"{axes[name]}"
                    )
            for name in uses:
                if name not in showing:
                    raise ValueError(
                        f"Step {number} acts on {name}, which isn't showing"
                    )
            if isinstance(step, HideStep | TransformStep):
                showing -= set(uses)
            showing |= set(shows)
        return self


Box = tuple[float, float, float, float]
"""The smallest rectangle around an object's points, as its left, bottom, right and top
edges"""


class Frame(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    step: int = Field(ge=0)
    """The step the frame is in, from 0"""

    t: float
    """How far into its step the frame is, in seconds"""

    boxes: dict[str, Box]
    """Each object in the frame, by its id"""


class SceneRun(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    error: str
    """Why the sandbox couldn't draw the scene, empty when it did"""

    frame_width: float
    """The width of the scene's frame, centred on 0"""

    frame_height: float
    """The height of the scene's frame, centred on 0"""

    frames: tuple[Frame, ...]
    """Each frame the sandbox drew, and the scene after each step"""
