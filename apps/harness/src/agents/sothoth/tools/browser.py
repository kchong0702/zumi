import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from functools import partial
from uuid import UUID

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langchain_mcp_adapters.sessions import (
    StdioConnection,
    StreamableHttpConnection,
    create_session,
)
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent
from z0_guardrail import AGENT_TRUST, Origin

from src.clients.sandbox import BillSandbox, open_sandbox
from src.clients.sandbox_templates import CDP_PORT, DEVTOOLS_ACTIVE_PORT
from src.core.config import BrowserCommand, BrowserServer, E2BBrowser

BROWSER_TOOLS = frozenset(
    {
        "browser_navigate",
        "browser_navigate_back",
        "browser_snapshot",
        "browser_find",
        "browser_click",
        "browser_type",
        "browser_press_key",
        "browser_select_option",
        "browser_hover",
        "browser_wait_for",
        "browser_tabs",
        "browser_handle_dialog",
    }
)
"""The Playwright MCP tools the agent gets; the others run code, touch files, read
the network or take screenshots"""

INTERRUPTED_BY_ERROR_PAGE = (
    'is interrupted by another navigation to "chrome-error://chromewebdata/"'
)
"""What Playwright MCP says when a navigation starts while Chromium is still
committing the error page of the previous, failed one"""


async def _as_page(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
    retry_s: float,
) -> CallToolResult | ToolMessage | Command:
    """Runs the tool without saving its output to a file, once more after retry_s if
    an error page interrupted its navigation, and returns its text in <page untrusted>"""
    request = request.override(
        args={key: value for key, value in request.args.items() if key != "filename"}
    )
    result = await handler(request)
    if (
        request.name == "browser_navigate"
        and isinstance(result, CallToolResult)
        and any(
            isinstance(block, TextContent) and INTERRUPTED_BY_ERROR_PAGE in block.text
            for block in result.content
        )
    ):
        await asyncio.sleep(retry_s)
        result = await handler(request)
    if not isinstance(result, CallToolResult):
        return result
    return result.model_copy(
        update={
            "content": [
                TextContent(
                    type="text",
                    text=AGENT_TRUST.wrap("page", block.text, Origin.outside),
                )
                if isinstance(block, TextContent)
                else block
                for block in result.content
            ]
        }
    )


@asynccontextmanager
async def _sandbox_browser(
    browser: E2BBrowser,
    run_id: UUID,
    bill: BillSandbox,
    stops: list[asyncio.Task[None]] | None,
) -> AsyncIterator[StdioConnection]:
    """Starts a browser sandbox and yields a Playwright MCP that drives its Chromium
    over CDP; the sandbox stops on exit"""
    async with open_sandbox(
        browser.sandbox,
        browser.sandbox.browser_template,
        browser.api_key,
        run_id,
        bill,
        serves_localhost=True,
        stops=stops,
    ) as run_sandbox:
        started = await run_sandbox.start()
        path = (await started.files.read(DEVTOOLS_ACTIVE_PORT)).splitlines()[1]
        yield StdioConnection(
            transport="stdio",
            command=browser.browser.command,
            args=list(browser.browser.args),
            env={
                "PLAYWRIGHT_MCP_CDP_ENDPOINT": f"wss://{started.get_host(CDP_PORT)}{path}",
                "PLAYWRIGHT_MCP_CDP_HEADERS": "e2b-traffic-access-token: "
                f"{started.traffic_access_token}",
            },
        )


@asynccontextmanager
async def open_browser(
    browser: BrowserCommand | BrowserServer | E2BBrowser,
    run_id: UUID,
    bill: BillSandbox,
    stops: list[asyncio.Task[None]] | None = None,
) -> AsyncIterator[list[BaseTool]]:
    """Yields the browser tools of a Playwright MCP session that closes on exit, for an
    E2B browser in a sandbox of its own, whose stops is open_sandbox's"""
    async with (
        _sandbox_browser(browser, run_id, bill, stops)
        if isinstance(browser, E2BBrowser)
        else nullcontext(
            StdioConnection(
                transport="stdio", command=browser.command, args=list(browser.args)
            )
            if isinstance(browser, BrowserCommand)
            else StreamableHttpConnection(transport="streamable_http", url=browser.url)
        ) as connection,
        create_session(connection) as session,
    ):
        await session.initialize()
        yield [
            tool.model_copy(
                update={"metadata": {**(tool.metadata or {}), "codename": "Traversal"}}
            )
            for tool in await load_mcp_tools(
                session,
                tool_interceptors=[
                    partial(
                        _as_page,
                        retry_s=(
                            browser.browser
                            if isinstance(browser, E2BBrowser)
                            else browser
                        ).navigation_retry_s,
                    )
                ],
            )
            if tool.name in BROWSER_TOOLS
        ]
