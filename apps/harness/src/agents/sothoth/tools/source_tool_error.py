import structlog
from langchain.agents.middleware import ToolCallRequest

SOURCE_TOOLS = frozenset({"fetch_source", "find_images", "save_image"})
"""The tools that read sources from the web, whose unexpected failures
source_tool_error answers"""


def source_tool_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs an unexpected failure of a tool that reads sources and answers with only
    its type"""
    tool = request.tool_call["name"]
    structlog.stdlib.get_logger().warning(
        "a source tool failed", tool=tool, exc_info=error
    )
    return f"{tool} failed: {type(error).__name__}"
