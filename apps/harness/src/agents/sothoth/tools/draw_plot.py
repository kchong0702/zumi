from functools import partial, update_wrapper
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.tools.visuals import save_visual, wiki_file
from src.core.config import VisualsSettings
from src.infrastructure.visuals import Sandbox, VisualFailed, render_plot


async def _draw_plot(
    sandbox: Sandbox,
    root: Path,
    settings: VisualsSettings,
    written: set[Path],
    path: str,
    code: str,
) -> str:
    """Draws a plot with matplotlib in a sandbox and saves it to the wiki, as a .png or,
    when it moves, a .gif"""
    file = wiki_file(root, path, (".png", ".gif"), written)
    try:
        drawn = await render_plot(sandbox, code, file.suffix.lower(), settings)
    except VisualFailed as error:
        raise ToolException(str(error)) from error
    return await save_visual(root, file, drawn, written)


def draw_plot_tool(
    sandbox: Sandbox, root: Path, settings: VisualsSettings, written: set[Path]
) -> BaseTool:
    """draw_plot, which runs matplotlib in sandbox and saves the plot to the wiki
    checkout at root, adding it to written, the run's drawings"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_draw_plot, sandbox, root, settings, written), _draw_plot
        ),
        name="draw_plot",
        args_schema=create_model(
            "DrawPlotArgs",
            __config__=ConfigDict(extra="forbid"),
            path=(
                str,
                Field(
                    description="Where in the wiki to save the plot, such as "
                    "/wiki/maths/parabola.png: .png for a still plot, .gif for one "
                    "that moves"
                ),
            ),
            code=(
                str,
                Field(
                    description="Python that draws the plot with matplotlib's pyplot, "
                    "already imported as plt, and numpy as np; for a .gif, assign a "
                    "matplotlib animation to `animation`"
                ),
            ),
        ),
        handle_tool_error=True,
    )
