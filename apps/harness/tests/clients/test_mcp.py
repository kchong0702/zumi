from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import override

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from src.agents.untrusted import untrusted_results
from src.clients.mcp import load_tools
from src.clients.zumi_api import RunTokenAuth
from src.core.config import McpSettings, get_settings
from src.features.runs.schemas import ToolUsage
from tests.agents.sothoth.test_sources import _call
from tests.agents.zumi.test_zumi import _serve
from tests.conftest import KeptUsage, ScriptedChatModel


class _NoTokens(RunTokenAuth):
    def __init__(self) -> None:
        """Sends the MCP server no token"""

    @override
    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        yield request


def _tried(provider: str, failed: bool, results: int = 0) -> dict[str, object]:
    return {"provider": provider, "failed": failed, "results": results}


@pytest.mark.parametrize(
    ("answer", "failed", "priced"),
    [
        (
            {
                "provider": "tavily",
                "results": [],
                "tried": [_tried("exa", True), _tried("tavily", False, 12)],
            },
            False,
            [("exa", True, "0.007"), ("tavily", False, "0.008")],
        ),
        (
            {
                "provider": "exa",
                "results": [],
                "tried": [_tried("exa", False, 13), _tried("cohere", True, 13)],
            },
            False,
            [("exa", False, "0.010"), ("cohere", True, "0.002")],
        ),
        (
            {"tried": [_tried("exa", True), _tried("public_sites", True)]},
            True,
            [("exa", True, "0.007"), ("public_sites", True, "0")],
        ),
        (
            {"provider": "brave", "results": []},
            False,
            [("brave", False, "0.005")],
        ),
        (None, True, [(None, True, "0")]),
    ],
    ids=["fell back", "ranked", "all failed", "an older server", "no detail"],
)
async def test_a_search_costs_each_provider_it_tried(
    answer: dict[str, object] | None,
    failed: bool,
    priced: list[tuple[str | None, bool, str]],
):
    server = FastMCP("mcp")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def web_search(query: str) -> CallToolResult:
        """Searches the web"""
        return CallToolResult(
            content=[TextContent(type="text", text="What it found")],
            structuredContent=answer,
            isError=failed,
        )

    spend = get_settings().spend
    usage = KeptUsage(
        spend.model_copy(
            update={"tool_prices": {**spend.tool_prices, "cohere": Decimal("0.002")}}
        )
    )
    for url in _serve(server.streamable_http_app()):
        tools = await load_tools(
            McpSettings(url=url), _NoTokens(), (), [untrusted_results]
        )
        state = await create_agent(
            ScriptedChatModel(
                replies=[_call("web_search", "call-1", query="pods"), AIMessage("Ok.")]
            ),
            tools,
        ).ainvoke({"messages": [HumanMessage("Find pods.")]}, {"callbacks": [usage]})

    [result] = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    calls = [call for call in usage._calls if isinstance(call, ToolUsage)]
    assert [(call.provider, call.failed, call.cost) for call in calls] == [
        (provider, failed, Decimal(cost)) for provider, failed, cost in priced
    ]
    assert [call.duration_ms for call in calls[1:]] == [0] * (len(calls) - 1)
    assert result.status == ("error" if failed else "success")
    assert "What it found\n</web_search" in result.text
