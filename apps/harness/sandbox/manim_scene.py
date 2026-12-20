import json
import sys
import tomllib
from pathlib import Path

import numpy as np
from manim import (
    Arrow,
    Axes,
    Circle,
    Create,
    Dot,
    FadeIn,
    FadeOut,
    Indicate,
    Line,
    MathTex,
    Mobject,
    Rectangle,
    ReplacementTransform,
    Scene,
    Text,
    Write,
    tempconfig,
)

FUNCTIONS = {
    name: getattr(np, name)
    for name in (
        "sin",
        "cos",
        "tan",
        "arcsin",
        "arccos",
        "arctan",
        "sinh",
        "cosh",
        "tanh",
        "exp",
        "log",
        "log2",
        "log10",
        "sqrt",
        "abs",
        "pi",
        "e",
    )
}


class PlanFailed(Exception):
    pass


def point(at: list[float]) -> np.ndarray:
    return np.array([at[0], at[1], 0.0])


def build(thing: dict, built: dict[str, Mobject], style: dict) -> Mobject:
    kind = thing["kind"]
    colour = style["colours"][thing["colour"]]
    match kind:
        case "text":
            made = Text(
                thing["text"],
                font=style["font"],
                font_size=style["font_sizes"][thing["size"]],
                color=colour,
            )
        case "maths":
            made = MathTex(
                thing["latex"],
                font_size=style["font_sizes"][thing["size"]],
                color=colour,
            )
        case "circle":
            made = Circle(
                radius=thing["radius"],
                color=colour,
                fill_opacity=1 if thing["filled"] else 0,
                stroke_width=style["stroke_width"],
            )
        case "rectangle":
            made = Rectangle(
                width=thing["width"],
                height=thing["height"],
                color=colour,
                fill_opacity=1 if thing["filled"] else 0,
                stroke_width=style["stroke_width"],
            )
        case "dot":
            made = Dot(radius=style["dot_radius"], color=colour)
        case "arrow" | "line":
            made = (Arrow if kind == "arrow" else Line)(
                start=point(thing["start"]),
                end=point(thing["end"]),
                buff=0,
                color=colour,
                stroke_width=style["stroke_width"],
            )
        case "axes":
            made = Axes(
                x_range=thing["x_range"],
                y_range=thing["y_range"],
                x_length=thing["width"],
                y_length=thing["height"],
                axis_config={"color": colour, "include_numbers": False},
            )
        case "graph":
            expression = compile(thing["expression"], thing["id"], "eval")
            made = built[thing["axes"]].plot(
                lambda x: float(
                    eval(expression, {"__builtins__": {}, **FUNCTIONS, "x": x})
                ),
                x_range=thing["x_range"],
                color=colour,
                stroke_width=style["stroke_width"],
            )
    if "at" in thing:
        made.move_to(point(thing["at"]))
    return made


def box(made: Mobject) -> list[float] | None:
    points = made.get_all_points()
    if len(points) == 0:
        return None
    low, high = points.min(axis=0), points.max(axis=0)
    return [float(low[0]), float(low[1]), float(high[0]), float(high[1])]


class PlanScene(Scene):
    def __init__(self, plan: dict, style: dict, frames: list[dict]) -> None:
        self.plan = plan
        self.style = style
        self.frames = frames
        self.built: dict[str, Mobject] = {}
        self.step = 0
        super().__init__()

    def record(self, t: float) -> None:
        self.frames.append(
            {
                "step": self.step,
                "t": float(t),
                "boxes": {
                    name: found
                    for name, made in self.built.items()
                    if made in self.mobjects and (found := box(made)) is not None
                },
            }
        )

    def update_to_time(self, t: float) -> None:
        super().update_to_time(t)
        self.record(t)

    def construct(self) -> None:
        for thing in self.plan["objects"]:
            try:
                self.built[thing["id"]] = build(thing, self.built, self.style)
            except Exception as error:
                raise PlanFailed(
                    f"`{thing['id']}` could not be drawn: {type(error).__name__}: "
                    f"{error}"
                ) from error
        kinds = {thing["id"]: thing["kind"] for thing in self.plan["objects"]}
        for number, step in enumerate(self.plan["steps"]):
            self.step = number
            seconds = step["seconds"]
            match step["action"]:
                case "show":
                    animations = [
                        Write(self.built[name])
                        if kinds[name] in ("text", "maths")
                        else FadeIn(self.built[name])
                        if kinds[name] == "dot"
                        else Create(self.built[name])
                        for name in step["ids"]
                    ]
                case "hide":
                    animations = [FadeOut(self.built[name]) for name in step["ids"]]
                case "move":
                    animations = [
                        self.built[step["id"]].animate.move_to(point(step["to"]))
                    ]
                case "transform":
                    animations = [
                        ReplacementTransform(
                            self.built[step["id"]], self.built[step["into"]]
                        )
                    ]
                case "highlight":
                    animations = [Indicate(self.built[step["id"]])]
                case _:
                    self.wait(seconds)
                    self.record(seconds)
                    continue
            self.play(*animations, run_time=seconds)
            self.record(seconds)


def main(plan_file: str, suffix: str) -> None:
    style = tomllib.loads(Path("visuals_style.toml").read_text())
    frame = style["frame"]
    frames: list[dict] = []
    result = {
        "error": "",
        "frame_width": frame["width"],
        "frame_height": frame["height"],
        "frames": frames,
    }
    try:
        with tempconfig(
            {
                "format": suffix,
                "frame_width": frame["width"],
                "frame_height": frame["height"],
                "pixel_width": frame["pixel_width"],
                "pixel_height": frame["pixel_height"],
                "frame_rate": style["frame_rate"],
                "background_color": style["background"],
                "media_dir": "media",
                "output_file": "scene",
                "disable_caching": True,
                "progress_bar": "none",
                "verbosity": "ERROR",
            }
        ):
            PlanScene(json.loads(Path(plan_file).read_text()), style, frames).render()
        Path(f"scene.{suffix}").write_bytes(
            next(Path("media").rglob(f"scene.{suffix}")).read_bytes()
        )
    except PlanFailed as error:
        result["error"] = str(error)
    Path("result.json").write_text(json.dumps(result))


if __name__ == "__main__":
    main(*sys.argv[1:])
