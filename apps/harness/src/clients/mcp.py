import hashlib
from collections.abc import Collection, Mapping
from uuid import uuid4

import httpx2
import structlog
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills.client import SkillsClientExtension
from fastmcp.skills.models import MCPSkill
from langchain.agents.middleware import ToolCallRequest
from langchain.mcp import MCPAdapter
from langchain_core.tools import BaseTool, ToolException
from mcp.types import TextResourceContents
from pydantic import JsonValue

from src.clients.errors import RunTokenRefused, RunTokenUnavailable
from src.clients.zumi_api import TOOL_CALL_ID, RunTokenAuth
from src.core.config import McpSettings
from src.infrastructure.observability.propagation import traced_client


def _reason(error: BaseException) -> str:
    """error's message, or the messages of the errors it groups or the run token or
    HTTP error that caused it; a fixed one for an HTTP failure"""
    if isinstance(error, RunTokenRefused | RunTokenUnavailable):
        return str(error)
    if isinstance(
        error.__cause__, RunTokenRefused | RunTokenUnavailable | httpx2.HTTPError
    ):
        return _reason(error.__cause__)
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_reason(grouped) for grouped in error.exceptions)
    if isinstance(error, httpx2.HTTPError):
        return "The MCP server refused the call or failed"
    return str(error) or type(error).__name__


def mcp_tool_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs a failed MCP tool call and returns its error text, naming the tool"""
    structlog.stdlib.get_logger().warning(
        "the MCP server failed a tool call",
        tool=request.tool_call["name"],
        exc_info=error,
    )
    return f"The MCP server could not run {request.tool_call['name']}: {_reason(error)}"


def read_only(tool: BaseTool) -> bool:
    """Whether the MCP server marks the tool readOnlyHint"""
    return bool(
        (tool.metadata or {})
        .get("mcp", {})
        .get("tool", {})
        .get("annotations", {})
        .get("read_only_hint")
    )


MARKETPLACE_ITEM = "com.zumi/marketplace-item"
"""The _meta key under which the Zumi API names the marketplace item a tool is of"""


def switched_off(tool: BaseTool, capabilities_off: Collection[str]) -> bool:
    """Whether the tool is of a marketplace item named in capabilities_off"""
    return (tool.metadata or {}).get("mcp", {}).get("tool", {}).get("_meta", {}).get(
        MARKETPLACE_ITEM
    ) in capabilities_off


def _client(url: str, mcp: McpSettings, run_tokens: RunTokenAuth) -> Client:
    """A client of the MCP server at url with the run's tokens"""
    return Client(
        StreamableHttpTransport(
            url, auth=run_tokens, httpx_client_factory=traced_client
        ),
        timeout=mcp.timeout_s,
        extensions=[SkillsClientExtension()],
    )


async def load_tools(
    mcp: McpSettings,
    run_tokens: RunTokenAuth | None,
    taken: Collection[str],
    *,
    writes: bool = False,
) -> list[BaseTool]:
    """The MCP server's read-only tools, and with writes its others too, but none named
    in taken, called with the run's tokens; none without an MCP server"""
    if mcp.url is None or run_tokens is None:
        return []
    tools: list[BaseTool] = []
    try:
        tools = await MCPAdapter(_client(mcp.url, mcp, run_tokens)).list_tools()
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the MCP server's tools", exc_info=True
        )
    withheld = [tool.name for tool in tools if not writes and not read_only(tool)]
    if withheld:
        structlog.stdlib.get_logger().info(
            "the agent runs without the MCP server's tools that write", tools=withheld
        )
    clashing = [tool.name for tool in tools if tool.name in taken]
    if clashing:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the MCP server's tools named like its own",
            tools=clashing,
        )
    return [
        tool for tool in tools if tool.name not in withheld and tool.name not in taken
    ]


async def read_tool(
    mcp: McpSettings,
    run_tokens: RunTokenAuth | None,
    tool: str,
    args: dict[str, JsonValue],
) -> CallToolResult:
    """What the MCP server's tool answers the harness itself, not a model"""
    if mcp.url is None or run_tokens is None:
        raise ToolException("There is no MCP server")
    token = TOOL_CALL_ID.set(uuid4().hex)
    try:
        async with _client(mcp.url, mcp, run_tokens) as client:
            return await client.call_tool(tool, args, raise_on_error=False)
    finally:
        TOOL_CALL_ID.reset(token)


async def list_skills(
    mcp: McpSettings, run_tokens: RunTokenAuth | None
) -> dict[str, str]:
    """The digest of each file of the skills the run's user installed, by path, such as
    /daily-plan/SKILL.md; none without an MCP server, or when it fails"""
    if mcp.url is None or run_tokens is None:
        return {}
    skills: list[MCPSkill] = []
    try:
        async with _client(mcp.url, mcp, run_tokens) as client:
            skills = await client.list_skills()
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the user's skills", exc_info=True
        )
    return {
        file.uri.removeprefix("skill:/"): file.digest
        for skill in skills
        if isinstance(skill.resources, list)
        for file in skill.resources
    }


async def read_skill_files(
    mcp: McpSettings, run_tokens: RunTokenAuth | None, digests: Mapping[str, str]
) -> dict[str, str]:
    """The text of each file in digests, by path, that the MCP server serves and that
    matches its digest"""
    files: dict[str, str] = {}
    if mcp.url is None or run_tokens is None:
        return files
    try:
        async with _client(mcp.url, mcp, run_tokens) as client:
            for path, digest in digests.items():
                text = "".join(
                    contents.text
                    for contents in await client.read_resource(f"skill:/{path}")
                    if isinstance(contents, TextResourceContents)
                )
                if f"sha256:{hashlib.sha256(text.encode()).hexdigest()}" != digest:
                    structlog.stdlib.get_logger().error(
                        "the agent reads no skill file that doesn't match its digest",
                        file=path,
                    )
                    continue
                files[path] = text
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent reads some or none of the skill files", exc_info=True
        )
    return files
