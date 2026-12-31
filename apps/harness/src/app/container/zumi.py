import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from typing import Protocol
from uuid import UUID

from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from dependency_injector import containers, providers
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    SummarizationMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from z0_guardrail import AGENT_TRUST, ApprovalCheckSettings, Origin

from src.agents import (
    Agent,
    described,
    model_call_middleware,
    model_router_middleware,
)
from src.agents.learner import LearnerMiddleware
from src.agents.memory import (
    MemoryRecallMiddleware,
    MemoryRetainMiddleware,
    MemoryStore,
)
from src.agents.pictures import PicturesMiddleware
from src.agents.prompt import read_prompt
from src.agents.research_off import research_modes_off
from src.agents.steer import SteerMiddleware
from src.agents.untrusted import untrusted_results
from src.agents.zumi.account_question import ask_account_question
from src.agents.zumi.approval_middleware import ApprovalMiddleware
from src.agents.zumi.async_tasks import AsyncTasksMiddleware
from src.agents.zumi.daily_limit_middleware import DailyLimitMiddleware
from src.agents.zumi.installed_skills import installed_skills
from src.agents.zumi.research_mode_middleware import (
    HAND_OFFS,
    ResearchModeMiddleware,
)
from src.agents.zumi.run_limit_middleware import RunLimitMiddleware
from src.agents.zumi.scheduled_job_middleware import ScheduledJobMiddleware
from src.agents.zumi.tell_time import tell_time
from src.agents.zumi.tools import research_agent_tool
from src.app.agui import Executable
from src.app.preferences import RESEARCH, get_preferences
from src.clients.llm_providers import llm_provider
from src.clients.mcp import (
    load_skills,
    load_tools,
    mcp_tool_error,
    read_tool,
)
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    DeepResearchSettings,
    LearnerSettings,
    McpSettings,
    PicturesSettings,
    Settings,
    SpendSettings,
    SummarizationSettings,
)
from src.core.runners.runner import Runner
from src.features.runs.repository import get_run_spend
from src.features.threads.enums import ThreadKind
from src.infrastructure import PRIVATE


class OpenSothoth(Protocol):
    def __call__(
        self,
        run_id: UUID,
        run_tokens: RunTokenAuth | None,
        user_id: UUID,
        *,
        retains: bool,
    ) -> AbstractAsyncContextManager[CompiledStateGraph]:
        """Opens the research agent's graph for run_id of user_id with the run's
        tokens, keeping what the user said only when it retains"""
        ...


MARKETPLACE_ITEM = "com.zumi/marketplace-item"
"""The _meta key under which the Zumi API names the marketplace item a tool is of"""

TOOL_ORIGINS = {
    "list_schedules": Origin.user,
    "create_schedule": Origin.user,
    "update_schedule": Origin.user,
    "delete_schedule": Origin.user,
}
"""Where the answer of an MCP tool comes from; outside for a tool not listed"""


async def _untrusted_accounts(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """The MCP tool's answer as text alone, marked untrusted and private unless Zumi may
    take instructions from its origin"""
    if not AGENT_TRUST.is_untrusted(TOOL_ORIGINS.get(request.name, Origin.outside)):
        return await handler(request)
    result = await untrusted_results(request, handler, PRIVATE)
    if not isinstance(result, CallToolResult):
        return result
    content = dict(result.structuredContent or {})
    content.pop("data", None)
    return result.model_copy(update={"structuredContent": content})


@asynccontextmanager
async def open_zumi(
    run_id: UUID,
    run_tokens: RunTokenAuth | None,
    user_id: UUID,
    agent: Agent,
    model: Callable[[], BaseChatModel],
    summarization_model: Callable[[], BaseChatModel],
    model_router: Callable[[], Sequence[AgentMiddleware]],
    model_middleware: Callable[[], Sequence[AgentMiddleware]],
    recursion_limit: int | None,
    checkpointer: Callable[[], BaseCheckpointSaver],
    open_research_agent: OpenSothoth,
    summarization: SummarizationSettings,
    pictures: PicturesSettings,
    mcp: McpSettings,
    memory: MemoryStore | None,
    store: Callable[[], BaseStore],
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
    sessions: async_sessionmaker[AsyncSession],
    runner: Callable[[], Runner],
    deep_research: DeepResearchSettings,
    cancel_wait_s: float,
    check_model: Callable[[], BaseChatModel],
    guardrail: ApprovalCheckSettings,
    spend: SpendSettings,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds zumi for one run of user_id with the research agent hand-off, which keeps
    nothing of the user's, the MCP server's tools but web_search, whose answers are
    untrusted unless they are about the user's jobs, with the run's tokens, the user's
    OK before one that changes something as they chose and what their account's provider
    asks them about a call, the pictures the user attached, the skills the user
    installed, the time where the user is, the user's memories, recalled and kept, deep
    research as background tasks and the user's messages sent to steer the run, without
    what the user switched off and within the cost they let one run and one day
    have"""
    preferences = await get_preferences(store(), user_id)
    off = preferences.capabilities_off
    limits = preferences.limited(spend)
    open_research = partial(
        open_research_agent, run_id, run_tokens, user_id, retains=False
    )
    own_tools = [] if RESEARCH in off else [research_agent_tool(open_research)]
    tasks = AsyncTasksMiddleware(
        sessions, runner(), deep_research, cancel_wait_s, starts=RESEARCH not in off
    )
    loaded_tools, skill_files = await asyncio.gather(
        load_tools(
            mcp,
            run_tokens,
            {
                "read_file",
                "update_async_task",
                *HAND_OFFS.values(),
                *(tool.name for tool in tasks.tools),
            },
            [_untrusted_accounts, ask_account_question],
            writes=True,
        ),
        load_skills(mcp, run_tokens),
    )
    mcp_tools = [
        tool
        for tool in loaded_tools
        if tool.name != "web_search"
        and (tool.metadata or {}).get("_meta", {}).get(MARKETPLACE_ITEM) not in off
    ]
    yield create_agent(
        model(),
        [
            described(tool, agent.profile.tool_description_overrides)
            for tool in [*own_tools, *mcp_tools]
        ],
        system_prompt="\n\n".join(
            [
                read_prompt(agent.system_prompt),
                read_prompt(
                    agent.folder
                    / ("research_off.md" if RESEARCH in off else "research.md")
                ),
            ]
        ),
        middleware=[
            SteerMiddleware(),
            ScheduledJobMiddleware(),
            tell_time,
            *(
                []
                if run_tokens is None
                else [PicturesMiddleware(run_tokens.read_upload, pictures)]
            ),
            SummarizationMiddleware(
                summarization_model(),
                trigger=("tokens", summarization.trigger_tokens),
                keep=("messages", summarization.keep_messages),
            ),
            PatchToolCallsMiddleware(),
            ApprovalMiddleware(
                mcp_tools,
                store(),
                user_id,
                check_model,
                guardrail,
                partial(read_tool, mcp, run_tokens),
            ),
            RunLimitMiddleware(
                limits, partial(get_run_spend, sessions, run_id, limits.currency)
            ),
            ToolErrorMiddleware(mcp_tool_error, tools=mcp_tools),
            *(
                []
                if memory is None
                else [MemoryRetainMiddleware(memory, user_id, run_id)]
            ),
            ResearchModeMiddleware(open_research, sessions, runner()),
            *([research_modes_off] if RESEARCH in off else []),
            DailyLimitMiddleware(sessions, user_id, limits),
            LearnerMiddleware(
                store(),
                user_id,
                label_model,
                learner,
                claims=True,
                explains=False,
            ),
            tasks,
            *([] if memory is None else [MemoryRecallMiddleware(memory, user_id)]),
            *model_router(),
            *model_middleware(),
            *await installed_skills(
                {
                    path: text
                    for path, text in skill_files.items()
                    if path.split("/")[1] not in off
                }
            ),
        ],
        checkpointer=checkpointer(),
        name=agent.name,
    ).with_config(recursion_limit=recursion_limit)


class ZumiContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    memory = providers.Dependency()
    """Where the agent recalls and keeps what the user says about themselves"""

    store = providers.Dependency()
    """LangGraph's Postgres store, which keeps what each user knows and their
    preferences"""

    label_model = providers.Dependency()
    """Makes the chat model that writes short labels, such as a message's topics"""

    named_model = providers.Dependency()
    """Makes a new chat model by its exact name, such as an agent's fallback"""

    classifier_model = providers.Dependency()
    """Makes the chat model that picks the model an agent runs on for a run"""

    open_research_agent = providers.Dependency()
    """Opens the research agent's graph"""

    sessions = providers.Dependency(instance_of=async_sessionmaker)
    """Sessions on the harness's own tables, which hold deep research tasks' runs"""

    runner = providers.Dependency()
    """Makes the runner, which starts, cancels and reads deep research tasks' runs"""

    model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["zumi"].reasoning_effort,
        max_tokens=registry.provided["zumi"].max_tokens,
        gateway=settings.provided.model_gateway,
        max_retries=0,
    )
    """A new chat model for zumi's model"""

    summarization_model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["zumi"].reasoning_effort,
        max_tokens=registry.provided["zumi"].max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model for zumi's model that summarizes its
    conversation"""

    model_router = providers.Factory(
        model_router_middleware,
        registry.provided["zumi"],
        named_model,
        settings.provided.model_router,
        classifier_model,
        settings.provided.models,
    )
    """New middleware that picks the model zumi runs on for a run, none while
    [model_router] is off"""

    model_middleware = providers.Factory(
        model_call_middleware,
        registry.provided["zumi"],
        named_model,
        settings.provided.model_retry,
    )
    """New middleware that zumi's model calls go through"""

    check_model = providers.Factory(
        llm_provider,
        settings.provided.approvals.check_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.approvals.check_reasoning_effort,
        max_tokens=settings.provided.approvals.check_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that judges Zumi's actions before they run"""

    agent_executable = providers.Singleton(
        Executable,
        name="zumi",
        model_provider=registry.provided["zumi"].model_provider,
        thread_kinds=frozenset({ThreadKind.general}),
        shared_state={"notes": "saved_notes"},
        answer_name="research-agent",
        asks_approval=True,
        open_graph=providers.Factory(
            partial,
            open_zumi,
            agent=registry.provided["zumi"],
            model=model.provider,
            summarization_model=summarization_model.provider,
            model_router=model_router.provider,
            model_middleware=model_middleware.provider,
            recursion_limit=registry.provided["zumi"].profile.recursion_limit,
            checkpointer=checkpointer.provider,
            open_research_agent=open_research_agent,
            summarization=settings.provided.summarization,
            pictures=settings.provided.pictures,
            mcp=settings.provided.mcp,
            memory=memory,
            store=store.provider,
            label_model=label_model,
            learner=settings.provided.learner,
            sessions=sessions,
            runner=runner,
            deep_research=settings.provided.deep_research,
            cancel_wait_s=settings.provided.runs.cancel_wait_s,
            check_model=check_model.provider,
            guardrail=settings.provided.approvals.guardrail,
            spend=settings.provided.spend,
        ),
    )
    """zumi served over AG-UI, built for each run"""
