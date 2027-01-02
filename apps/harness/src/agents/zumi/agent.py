from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from typing import NamedTuple

from agent_runtime.langgraph import SteerMiddleware
from deepagents.middleware.async_subagents import AsyncSubAgentMiddleware
from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    SummarizationMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from src.agents.builder import described
from src.agents.middlewares import (
    AssetImageMiddleware,
    ForceToolCallMiddleware,
    SendToolCallIdMiddleware,
)
from src.agents.prompt import read_prompt
from src.agents.registry import Agent
from src.agents.zumi.context import ZumiContext
from src.agents.zumi.middlewares.approval_middleware import ApprovalMiddleware
from src.agents.zumi.middlewares.installed_skills import installed_skills
from src.agents.zumi.middlewares.task_auth_middleware import TaskAuthMiddleware
from src.agents.zumi.tools import ResearchCallState
from src.clients.mcp import mcp_tool_error, read_skill_files, read_tool
from src.clients.zumi_api import RunTokenAuth
from src.core.config import Settings
from src.features.runs.constants import RESEARCH

MEMORY_TOOLS = {"hindsight_recall", "hindsight_reflect", "hindsight_retain"}
"""The MCP server's tools on the user's memories in Hindsight, which never ask the
user first"""


class Models(NamedTuple):
    main: Callable[[], BaseChatModel]
    """Makes the chat model zumi runs on"""

    summarization: Callable[[], BaseChatModel]
    """Makes the chat model that summarizes its conversation"""

    router: Callable[[], Sequence[AgentMiddleware]]
    """Makes the middleware that picks the model of a run, none while it is off"""

    calls: Callable[[], Sequence[AgentMiddleware]]
    """Makes the middleware its model calls go through"""

    check: Callable[[], BaseChatModel]
    """Makes the chat model that judges its actions before they run"""


def build_agent(
    agent: Agent,
    settings: Settings,
    models: Models,
    run_tokens: RunTokenAuth | None,
    capabilities_off: Collection[str],
    own_tools: Sequence[BaseTool],
    mcp_tools: Sequence[BaseTool],
    skill_files: Mapping[str, str],
    tasks: AsyncSubAgentMiddleware,
    task_auth: Sequence[TaskAuthMiddleware],
    steer: SteerMiddleware,
    checkpointer: BaseCheckpointSaver,
) -> CompiledStateGraph:
    """Builds zumi for one run with the tools, tasks and skills it was given, without
    what the user switched off"""
    return create_agent(
        models.main(),
        [
            described(tool, agent.profile.tool_description_overrides)
            for tool in [*own_tools, *mcp_tools]
        ],
        system_prompt="\n\n".join(
            [
                read_prompt(agent.system_prompt),
                read_prompt(
                    agent.folder
                    / (
                        "prompts/research_off.md"
                        if RESEARCH in capabilities_off
                        else "prompts/research.md"
                    )
                ),
            ]
        ),
        middleware=[
            steer,
            AssetImageMiddleware(
                None if run_tokens is None else run_tokens.read_upload,
                settings.pictures,
            ),
            SummarizationMiddleware(
                models.summarization(),
                trigger=("tokens", settings.summarization.trigger_tokens),
                keep=("messages", settings.summarization.keep_messages),
            ),
            PatchToolCallsMiddleware(),
            ApprovalMiddleware(
                [tool for tool in mcp_tools if tool.name not in MEMORY_TOOLS],
                models.check,
                settings.approvals.guardrail,
                partial(read_tool, settings.mcp, run_tokens),
            ),
            ToolErrorMiddleware(mcp_tool_error, tools=mcp_tools),
            SendToolCallIdMiddleware([tool.name for tool in mcp_tools]),
            ForceToolCallMiddleware(),
            *task_auth,
            tasks,
            *models.router(),
            *models.calls(),
            *installed_skills(
                {
                    path: digest
                    for path, digest in skill_files.items()
                    if path.split("/")[1] not in capabilities_off
                },
                partial(read_skill_files, settings.mcp, run_tokens),
            ),
        ],
        state_schema=ResearchCallState,
        context_schema=ZumiContext,
        checkpointer=checkpointer,
        name=agent.name,
    ).with_config(recursion_limit=agent.profile.recursion_limit)
