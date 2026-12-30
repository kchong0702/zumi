import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from typing import Protocol
from uuid import UUID

from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from dependency_injector import containers, providers
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware, ToolErrorMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import ToolMessage
from langchain_mcp_adapters.interceptors import MCPToolCallRequest
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import Agent, described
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
from src.agents.zumi.async_tasks import AsyncTasksMiddleware, CancelRun, StartRun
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
from src.app.agui import ServedAgent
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
from src.features.runs.repository import get_run_spend
from src.features.threads.enums import ThreadKind
from src.infrastructure import PRIVATE
from src.infrastructure.event_streams.run_event_stream import RunEventStream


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

SCHEDULE_TOOLS = {
    "list_schedules",
    "create_schedule",
    "update_schedule",
    "delete_schedule",
}


async def _untrusted_accounts(
    request: MCPToolCallRequest,
    handler: Callable[
        [MCPToolCallRequest], Awaitable[CallToolResult | ToolMessage | Command]
    ],
) -> CallToolResult | ToolMessage | Command:
    """The MCP tool's answer as text alone, marked untrusted and private unless the tool
    is about the user's own jobs"""
    if request.name in SCHEDULE_TOOLS:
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
    recursion_limit: int,
    checkpointer: Callable[[], BaseCheckpointSaver],
    open_research_agent: OpenSothoth,
    summarization: SummarizationSettings,
    pictures: PicturesSettings,
    mcp: McpSettings,
    memory: MemoryStore | None,
    learner_store: Callable[[], BaseStore],
    topic_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
    sessions: async_sessionmaker[AsyncSession],
    event_stream: RunEventStream,
    start_run: StartRun,
    cancel_run: CancelRun,
    deep_research: DeepResearchSettings,
    check_model: Callable[[], BaseChatModel],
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
    preferences = await get_preferences(learner_store(), user_id)
    off = preferences.capabilities_off
    limits = preferences.limited(spend)
    open_research = partial(
        open_research_agent, run_id, run_tokens, user_id, retains=False
    )
    own_tools = [] if RESEARCH in off else [research_agent_tool(open_research)]
    tasks = AsyncTasksMiddleware(
        sessions, start_run, cancel_run, deep_research, starts=RESEARCH not in off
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
    chat_model = model()
    yield create_agent(
        chat_model,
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
            SteerMiddleware(sessions, event_stream, agent.name),
            ScheduledJobMiddleware(),
            tell_time,
            *(
                []
                if run_tokens is None
                else [PicturesMiddleware(run_tokens.read_upload, pictures)]
            ),
            SummarizationMiddleware(
                chat_model,
                trigger=("tokens", summarization.trigger_tokens),
                keep=("messages", summarization.keep_messages),
            ),
            PatchToolCallsMiddleware(),
            ApprovalMiddleware(
                mcp_tools,
                learner_store(),
                user_id,
                check_model,
                partial(read_tool, mcp, run_tokens),
            ),
            RunLimitMiddleware(
                limits, partial(get_run_spend, sessions, run_id, limits.currency)
            ),
            *await installed_skills(
                {
                    path: text
                    for path, text in skill_files.items()
                    if path.split("/")[1] not in off
                }
            ),
            ToolErrorMiddleware(mcp_tool_error, tools=mcp_tools),
            *(
                []
                if memory is None
                else [MemoryRetainMiddleware(memory, user_id, run_id)]
            ),
            ResearchModeMiddleware(open_research, sessions, start_run),
            *([research_modes_off] if RESEARCH in off else []),
            DailyLimitMiddleware(sessions, user_id, limits),
            LearnerMiddleware(
                learner_store(),
                user_id,
                topic_model,
                learner,
                claims=True,
                explains=False,
            ),
            tasks,
            *([] if memory is None else [MemoryRecallMiddleware(memory, user_id)]),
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

    learner_store = providers.Dependency()
    """Where the learner model keeps what each user knows"""

    topic_model = providers.Dependency()
    """Makes the chat model that names a message's topics"""

    open_research_agent = providers.Dependency()
    """Opens the research agent's graph"""

    sessions = providers.Dependency(instance_of=async_sessionmaker)
    """Sessions on the harness's own tables, which hold deep research tasks' runs"""

    event_stream = providers.Dependency()
    """Where runs' events are recorded"""

    start_run = providers.Dependency()
    """Starts a run as the harness, for a deep research task"""

    cancel_run = providers.Dependency()
    """Cancels a deep research task's run and waits a while for it to end"""

    model = providers.Factory(
        llm_provider,
        registry.provided["zumi"].family,
        registry.provided["zumi"].model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model for zumi's family and model"""

    check_model = providers.Factory(
        llm_provider,
        settings.provided.approvals.check_family,
        settings.provided.approvals.check_model,
        reasoning_effort=settings.provided.reasoning_effort,
        max_tokens=settings.provided.approvals.check_max_tokens,
        gateway_url=settings.provided.gateway_url,
        gateway_key=settings.provided.gateway_key,
    )
    """A new chat model that judges Zumi's actions before they run"""

    served = providers.Singleton(
        ServedAgent,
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
            recursion_limit=settings.provided.recursion_limit,
            checkpointer=checkpointer.provider,
            open_research_agent=open_research_agent,
            summarization=settings.provided.summarization,
            pictures=settings.provided.pictures,
            mcp=settings.provided.mcp,
            memory=memory,
            learner_store=learner_store.provider,
            topic_model=topic_model,
            learner=settings.provided.learner,
            sessions=sessions,
            event_stream=event_stream,
            start_run=start_run,
            cancel_run=cancel_run,
            deep_research=settings.provided.deep_research,
            check_model=check_model.provider,
            spend=settings.provided.spend,
        ),
    )
    """zumi served over AG-UI, built for each run"""
