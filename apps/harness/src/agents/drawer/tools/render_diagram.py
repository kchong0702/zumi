from collections.abc import Awaitable, Callable
from functools import partial, update_wrapper

from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import Command
from pydantic import ConfigDict, Field, create_model

from src.infrastructure.diagrams import DiagramSpec, Rendered, diagram_failures
from src.infrastructure.diagrams.errors import DiagramUnrenderable

Render = Callable[[str], Awaitable[Rendered]]
"""Draws draw.io XML and measures where each cell landed"""


async def _render_diagram(
    spec: DiagramSpec, render: Render, max_renders: int, xml: str, runtime: ToolRuntime
) -> Command:
    """Draws xml with draw.io, shows the picture and lists every way it fails the
    spec's checks"""
    turn = runtime.state["messages"][-1]
    renders = runtime.state.get("renders", 0) + [
        call["id"]
        for call in (turn.tool_calls if isinstance(turn, AIMessage) else [])
        if call["name"] == "render_diagram"
    ].index(runtime.tool_call_id)
    if renders >= max_renders:
        content: str | list[str | dict] = (
            f"You rendered {max_renders} times, the most allowed. Stop now."
        )
        update = {}
    else:
        try:
            rendered = await render(xml)
        except DiagramUnrenderable as error:
            content = f"{error}. Fix the XML and render again."
            update = {"drawing": None, "renders": 1}
        else:
            failures = diagram_failures(spec, rendered)
            content = [
                {
                    "type": "text",
                    "text": "It passes every check."
                    if not failures
                    else "It fails:\n"
                    + "\n".join(f"- {failure}" for failure in failures),
                },
                *(
                    [
                        {
                            "type": "image",
                            "base64": rendered.png,
                            "mime_type": "image/png",
                        }
                    ]
                    if rendered.png
                    else []
                ),
            ]
            update = {
                "drawing": None if failures else rendered.svg,
                "renders": 1,
            }
    return Command(
        update={
            **update,
            "messages": [
                ToolMessage(
                    content,
                    tool_call_id=runtime.tool_call_id,
                    name="render_diagram",
                )
            ],
        }
    )


def render_diagram_tool(
    spec: DiagramSpec, render: Render, max_renders: int
) -> BaseTool:
    """render_diagram, which draws XML with render and checks it against spec, at
    most max_renders times"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(_render_diagram, spec, render, max_renders), _render_diagram
        ),
        name="render_diagram",
        args_schema=create_model(
            "RenderDiagramArgs",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True),
            xml=(str, Field(description="The diagram as draw.io XML, an mxGraphModel")),
            runtime=(ToolRuntime, Field(description="The tool call's runtime")),
        ),
    )
