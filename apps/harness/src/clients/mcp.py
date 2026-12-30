import hashlib
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from datetime import timedelta
from typing import Literal
from uuid import uuid4

import httpx
import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, ToolException
from langchain_mcp_adapters.interceptors import MCPToolCallRequest, ToolCallInterceptor
from langchain_mcp_adapters.sessions import StreamableHttpConnection, create_session
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.types import Command
from mcp.types import CallToolResult, TextContent, TextResourceContents
from pydantic import AnyUrl, BaseModel, ConfigDict, JsonValue

from src.clients.zumi_api import RunTokenAuth
from src.core.config import McpSettings
from src.infrastructure.observability.propagation import traced_client


def _reason(error: BaseException) -> str:
    """error's message, or the messages of the errors it groups; a fixed one for an
    HTTP failure"""
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_reason(grouped) for grouped in error.exceptions)
    if isinstance(error, httpx.HTTPError):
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


async def _send_tool_call_id(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """Calls the tool with its LangChain tool call id as the Idempotency-Key header"""
    if isinstance(request.runtime, ToolRuntime) and request.runtime.tool_call_id:
        request = request.override(
            headers={"Idempotency-Key": request.runtime.tool_call_id}
        )
    return await handler(request)


async def _keep_what_failed(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """Calls the tool, keeping the structured content of a failed result that lists the
    services it tried, which the adapter drops, in the ToolMessage's artifact"""
    result = await handler(request)
    if (
        not isinstance(result, CallToolResult)
        or not result.isError
        or "tried" not in (result.structuredContent or {})
        or not isinstance(request.runtime, ToolRuntime)
    ):
        return result
    return ToolMessage(
        "\n".join(
            block.text for block in result.content if isinstance(block, TextContent)
        ),
        name=request.name,
        tool_call_id=request.runtime.tool_call_id,
        status="error",
        artifact={"structured_content": result.structuredContent},
    )


def _connection(
    mcp: McpSettings, url: str, run_tokens: RunTokenAuth
) -> StreamableHttpConnection:
    """How to reach the MCP server at url with the run's tokens"""
    return StreamableHttpConnection(
        transport="streamable_http",
        url=url,
        auth=run_tokens,
        httpx_client_factory=traced_client,
        timeout=mcp.timeout_s,
        sse_read_timeout=mcp.timeout_s,
        session_kwargs={"read_timeout_seconds": timedelta(seconds=mcp.timeout_s)},
    )


async def load_tools(
    mcp: McpSettings,
    run_tokens: RunTokenAuth | None,
    taken: Collection[str],
    interceptors: Sequence[ToolCallInterceptor] = (),
    *,
    writes: bool = False,
) -> list[BaseTool]:
    """The MCP server's read-only tools, and with writes its others too, but none named
    in taken, called through interceptors with the run's tokens; none without an MCP
    server"""
    if mcp.url is None or run_tokens is None:
        return []
    tools: list[BaseTool] = []
    try:
        tools = await load_mcp_tools(
            None,
            connection=_connection(mcp, mcp.url, run_tokens),
            tool_interceptors=[_send_tool_call_id, _keep_what_failed, *interceptors],
        )
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the MCP server's tools", exc_info=True
        )
    withheld = [
        tool.name
        for tool in tools
        if not writes and not (tool.metadata or {}).get("readOnlyHint")
    ]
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
    connection = _connection(mcp, mcp.url, run_tokens)
    connection["headers"] = {"Idempotency-Key": uuid4().hex}
    async with create_session(connection) as session:
        await session.initialize()
        return await session.call_tool(tool, args)


class _ListSkills(BaseModel):
    model_config = ConfigDict(frozen=True, use_attribute_docstrings=True)

    method: Literal["skills/list"] = "skills/list"
    """The MCP Skills extension's (SEP-2640) request for every skill"""


class _SkillFile(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    uri: str
    """Where the file is read, such as skill://daily-plan/SKILL.md"""

    digest: str
    """sha256: and the file's SHA-256 in hex"""


class _Skill(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    uri: str
    """The URI of the skill's SKILL.md"""

    resources: tuple[_SkillFile, ...]
    """Every file of the skill"""


class _Skills(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    skills: tuple[_Skill, ...]
    """The skills the user installed"""


async def list_skills(
    mcp: McpSettings, run_tokens: RunTokenAuth | None
) -> dict[str, str]:
    """The digest of each file of the skills the run's user installed, by path, such as
    /daily-plan/SKILL.md; none without an MCP server, or when it fails"""
    if mcp.url is None or run_tokens is None:
        return {}
    skills: tuple[_Skill, ...] = ()
    try:
        async with create_session(_connection(mcp, mcp.url, run_tokens)) as session:
            await session.initialize()
            skills = (await session.send_request(_ListSkills(), _Skills)).skills
    except* Exception:
        structlog.stdlib.get_logger().warning(
            "the agent runs without the user's skills", exc_info=True
        )
    return {
        file.uri.removeprefix("skill:/"): file.digest
        for skill in skills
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
        async with create_session(_connection(mcp, mcp.url, run_tokens)) as session:
            await session.initialize()
            for path, digest in digests.items():
                text = "".join(
                    contents.text
                    for contents in (
                        await session.read_resource(AnyUrl(f"skill:/{path}"))
                    ).contents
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
