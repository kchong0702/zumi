import asyncio
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from typing import Protocol
from uuid import UUID

from agent_runtime.langgraph import SteerMiddleware
from deepagents.middleware.async_subagents import (
    AsyncSubAgent,
    AsyncSubAgentMiddleware,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from z0_guardrail import AGENT_TRUST, Origin

from src.agents.registry import Agent
from src.agents.untrusted import untrusted_tools
from src.agents.zumi.agent import Models, build_agent
from src.agents.zumi.middlewares.task_auth_middleware import TaskAuthMiddleware
from src.agents.zumi.tools import research_agent_tool
from src.clients.mcp import list_skills, load_tools, switched_off
from src.clients.zumi_api import RunTokenAuth
from src.core.config import Settings
from src.features.runs.constants import RESEARCH
from src.features.tasks.service import RESEARCH_GRAPH
from src.infrastructure import PRIVATE

TOOL_ORIGINS = {
    "list_schedules": Origin.USER,
    "create_schedule": Origin.USER,
    "update_schedule": Origin.USER,
    "delete_schedule": Origin.USER,
}
"""Where the answer of an MCP tool comes from; outside for a tool not listed"""


class OpenSothoth(Protocol):
    def __call__(
        self,
        run_id: UUID,
        run_tokens: RunTokenAuth | None,
        user_id: UUID,
        capabilities_off: Collection[str],
        *,
        retains: bool,
    ) -> AbstractAsyncContextManager[CompiledStateGraph]:
        """Opens the research agent's graph for run_id of user_id without what they
        switched off, keeping what they said only when it retains"""
        ...


@asynccontextmanager
async def make_graph(
    run_id: UUID,
    run_tokens: RunTokenAuth | None,
    user_id: UUID,
    capabilities_off: Collection[str],
    agent: Agent,
    settings: Settings,
    models: Models,
    open_research_agent: OpenSothoth,
    steer: SteerMiddleware,
    checkpointer: Callable[[], BaseCheckpointSaver],
) -> AsyncIterator[CompiledStateGraph]:
    """Loads what zumi uses for one run of user_id, the research agent, deep research
    tasks, the MCP server's tools and the user's skills, and builds it"""
    research_task = AsyncSubAgent(
        name="research-agent",
        description="Researches a question in depth in the background: it first asks "
        "the user to approve its research plan, then researches in rounds and writes a "
        "cited report",
        graph_id=RESEARCH_GRAPH,
        url=f"{str(settings.app.url).rstrip('/')}/tasks",
        update_strategy="enqueue",
    )
    tasks = AsyncSubAgentMiddleware(async_subagents=[research_task])
    loaded_tools, skill_files = await asyncio.gather(
        load_tools(
            settings.mcp,
            run_tokens,
            {
                "read_file",
                "ask_research_agent",
                *(tool.name for tool in tasks.tools),
            },
            writes=True,
        ),
        list_skills(settings.mcp, run_tokens),
    )
    mcp_tools = [
        tool
        for tool in loaded_tools
        if tool.name != "web_search" and not switched_off(tool, capabilities_off)
    ]
    if run_tokens is not None and not run_tokens.registered:
        tasks.tools = []
    yield build_agent(
        agent,
        settings,
        models,
        run_tokens,
        capabilities_off,
        []
        if RESEARCH in capabilities_off
        else [
            research_agent_tool(
                partial(
                    open_research_agent,
                    run_id,
                    run_tokens,
                    user_id,
                    capabilities_off,
                    retains=False,
                )
            )
        ],
        untrusted_tools(
            mcp_tools,
            [
                tool.name
                for tool in mcp_tools
                if AGENT_TRUST.is_untrusted(TOOL_ORIGINS.get(tool.name, Origin.OUTSIDE))
            ],
            PRIVATE,
        ),
        skill_files,
        tasks,
        []
        if run_tokens is None or not tasks.tools
        else [
            TaskAuthMiddleware(
                research_task, run_tokens, run_id, [tool.name for tool in tasks.tools]
            )
        ],
        steer,
        checkpointer(),
    )
