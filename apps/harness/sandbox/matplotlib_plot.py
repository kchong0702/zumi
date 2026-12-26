import json
import sys
import tomllib
import traceback
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from cycler import cycler
from matplotlib.animation import Animation, PillowWriter


def drawn(code_file: str, output: str, style: dict) -> str:
    namespace = {"plt": plt, "np": np}
    try:
        exec(compile(Path(code_file).read_text(), "plot.py", "exec"), namespace)
    except Exception as error:
        lines = [
            frame.lineno
            for frame in traceback.extract_tb(error.__traceback__)
            if frame.filename == "plot.py"
        ]
        where = f"line {lines[-1]}: " if lines else ""
        return f"{where}{type(error).__name__}: {error}"
    animation = namespace.get("animation")
    if output.endswith(".gif"):
        if not isinstance(animation, Animation):
            return "A .gif needs a matplotlib animation assigned to `animation`"
        animation.save(output, writer=PillowWriter(fps=style["frame_rate"]))
        return ""
    if animation is not None:
        return "`animation` is set, so save the plot as a .gif"
    if not plt.get_fignums() or not plt.gcf().get_axes():
        return "The code drew no plot"
    plt.gcf().savefig(output)
    return ""


def main(code_file: str, output: str) -> None:
    style = tomllib.loads(Path("visuals_style.toml").read_text())
    colours = style["colours"]
    frame = style["frame"]
    plt.rcParams.update(
        {
            "figure.figsize": (frame["pixel_width"] / 100, frame["pixel_height"] / 100),
            "figure.dpi": 100,
            "savefig.dpi": 100,
            "figure.facecolor": style["background"],
            "savefig.facecolor": style["background"],
            "axes.facecolor": style["background"],
            "axes.edgecolor": colours["muted"],
            "axes.labelcolor": colours["text"],
            "axes.titlecolor": colours["text"],
            "text.color": colours["text"],
            "xtick.color": colours["text"],
            "ytick.color": colours["text"],
            "grid.color": colours["muted"],
            "legend.facecolor": style["background"],
            "legend.edgecolor": colours["muted"],
            "font.family": [style["font"], "DejaVu Sans"],
            "axes.prop_cycle": cycler(
                color=[
                    colours[name]
                    for name in ("accent", "highlight", "positive", "negative")
                ]
            ),
        }
    )
    Path("result.json").write_text(
        json.dumps({"error": drawn(code_file, output, style)})
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
