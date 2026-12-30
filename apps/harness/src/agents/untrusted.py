from collections.abc import Collection, Sequence
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool, ToolException
from z0_guardrail import AGENT_TRUST, Origin


def _marked(name: str, content: Any, mark: str) -> Any:
    """content with each text block inside a tag named after the tool and marked"""
    if isinstance(content, str):
        return AGENT_TRUST.wrap_untrusted(name, content, Origin.OUTSIDE, mark)
    return [
        {
            **block,
            "text": AGENT_TRUST.wrap_untrusted(
                name, block["text"], Origin.OUTSIDE, mark
            ),
        }
        if isinstance(block, dict) and block.get("type") == "text"
        else block
        for block in content
    ]


def _untrusted(tool: StructuredTool, mark: str) -> StructuredTool:
    """tool, whose answer and error are marked as text others wrote, without the
    account's raw data"""
    call = tool.coroutine
    if call is None:
        return tool

    async def marked(**arguments: Any) -> tuple[Any, Any]:
        try:
            content, artifact = await call(**arguments)
        except ToolException as error:
            if isinstance(getattr(error, "tool_content", None), list):
                error.tool_content = _marked(tool.name, error.tool_content, mark)
            raise
        if isinstance(artifact, dict) and isinstance(
            artifact.get("structured_content"), dict
        ):
            artifact = {
                "structured_content": {
                    key: value
                    for key, value in artifact["structured_content"].items()
                    if key != "data"
                }
            }
        return _marked(tool.name, content, mark), artifact

    return tool.model_copy(update={"coroutine": marked})


def untrusted_tools(
    tools: Sequence[BaseTool], names: Collection[str], mark: str = "untrusted"
) -> list[BaseTool]:
    """tools, with the answers of those named in names marked as text others wrote
    inside the tool, so the model, the run's events and its traces see them marked"""
    return [
        _untrusted(tool, mark)
        if tool.name in names and isinstance(tool, StructuredTool)
        else tool
        for tool in tools
    ]
