from functools import partial, update_wrapper
from pathlib import Path

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from pydantic import ConfigDict, Field, create_model

from src.agents.sothoth.tools.visuals import save_visual, wiki_file
from src.core.config import MathsSettings, VisualsSettings
from src.infrastructure.visuals import (
    Sandbox,
    ScenePlan,
    VisualFailed,
    render_scene,
)


async def _animate_maths(
    sandbox: Sandbox,
    root: Path,
    settings: VisualsSettings,
    maths: MathsSettings,
    written: set[Path],
    path: str,
    plan: ScenePlan,
) -> str:
    """Draws a maths animation from a scene plan with Manim in a sandbox and saves it to
    the wiki, once no label overlaps another label or a solid shape and nothing leaves
    the frame in any frame"""
    file = wiki_file(root, path, (".gif", ".mp4"), written)
    try:
        drawn = await render_scene(sandbox, plan, file.suffix.lower(), settings, maths)
    except VisualFailed as error:
        raise ToolException(str(error)) from error
    return await save_visual(root, file, drawn, written)


def animate_maths_tool(
    sandbox: Sandbox,
    root: Path,
    settings: VisualsSettings,
    maths: MathsSettings,
    written: set[Path],
) -> BaseTool:
    """animate_maths, which renders scene plans with Manim in sandbox and saves them to
    the wiki checkout at root, adding each to written, the run's drawings"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_animate_maths, sandbox, root, settings, maths, written),
            _animate_maths,
        ),
        name="animate_maths",
        args_schema=create_model(
            "AnimateMathsArgs",
            __config__=ConfigDict(extra="forbid"),
            path=(
                str,
                Field(
                    description="Where in the wiki to save the animation, such as "
                    "/wiki/maths/derivative.gif: .gif or .mp4"
                ),
            ),
            plan=(ScenePlan, Field(description="The scene: its objects and steps")),
        ),
        handle_tool_error=True,
    )
