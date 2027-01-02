import asyncio
from collections.abc import Awaitable, Callable
from typing import override

from langchain.agents.middleware import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.sothoth.tools.browser import BROWSER_TOOLS

INTERRUPTED_BY_ERROR_PAGE = (
    'is interrupted by another navigation to "chrome-error://chromewebdata/"'
)
"""What Playwright MCP says when a navigation starts while Chromium is still
committing the error page of the previous, failed one"""


class BrowserPageMiddleware(AgentMiddleware):
    def __init__(self, retry_s: float) -> None:
        """Treats each browser tool's answer as a web page, navigating once more after
        retry_s when an error page interrupted the navigation"""
        super().__init__()
        self._retry_s = retry_s

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        """Runs the browser tool without saving its output to a file, and returns its
        text in <page untrusted>"""
        call = request.tool_call
        if call["name"] not in BROWSER_TOOLS:
            return await handler(request)
        request = request.override(
            tool_call={
                **call,
                "args": {
                    key: value
                    for key, value in call["args"].items()
                    if key != "filename"
                },
            }
        )
        result = await handler(request)
        if (
            call["name"] == "browser_navigate"
            and isinstance(result, ToolMessage)
            and INTERRUPTED_BY_ERROR_PAGE in result.text
        ):
            await asyncio.sleep(self._retry_s)
            result = await handler(request)
        if not isinstance(result, ToolMessage):
            return result
        return result.model_copy(
            update={
                "content": [
                    {
                        **block,
                        "text": AGENT_TRUST.wrap_untrusted(
                            "page", block["text"], Origin.OUTSIDE
                        ),
                    }
                    if isinstance(block, dict) and block.get("type") == "text"
                    else block
                    for block in result.content
                ]
                if isinstance(result.content, list)
                else AGENT_TRUST.wrap_untrusted("page", result.content, Origin.OUTSIDE)
            }
        )
