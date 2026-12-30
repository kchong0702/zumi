import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from uuid import UUID

from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool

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


@asynccontextmanager
async def _sandbox_browser(
    browser: E2BBrowser,
    run_id: UUID,
    bill: BillSandbox,
    stops: list[asyncio.Task[None]] | None,
) -> AsyncIterator[StdioTransport]:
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
        yield StdioTransport(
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
    """Opens a Playwright MCP session, on a browser sandbox of its own for an E2B
    browser, and yields its browser tools; the browser closes on exit, its sandbox
    through stops as open_sandbox's"""
    async with (
        _sandbox_browser(browser, run_id, bill, stops)
        if isinstance(browser, E2BBrowser)
        else nullcontext(
            StdioTransport(command=browser.command, args=list(browser.args))
            if isinstance(browser, BrowserCommand)
            else StreamableHttpTransport(browser.url)
        ) as transport,
        MCPAdapter(Client(transport)) as adapter,
    ):
        yield [
            tool.model_copy(
                update={"metadata": {**(tool.metadata or {}), "codename": "Traversal"}}
            )
            for tool in await adapter.list_tools()
            if tool.name in BROWSER_TOOLS
        ]
