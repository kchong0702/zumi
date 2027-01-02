from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import httpx
from agent_runtime.langgraph import SteerMiddleware
from deepagents.backends import StateBackend
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from deepagents.middleware.summarization import create_summarization_middleware
from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import builder
from src.agents.middlewares import (
    AssetImageMiddleware,
    ForceToolCallMiddleware,
    ForceToolContext,
    SendToolCallIdMiddleware,
    ToolScopeMiddleware,
    model_retry_middleware,
)
from src.agents.registry import Agent
from src.agents.sothoth.backend import WikiFilesystemBackend
from src.agents.sothoth.checks.citation_checker import checks_prompt
from src.agents.sothoth.middlewares.browser_page_middleware import BrowserPageMiddleware
from src.agents.sothoth.middlewares.deep_research import (
    DeepResearchMiddleware,
    todos_prompt,
)
from src.agents.sothoth.middlewares.notes_middleware import NotesMiddleware
from src.agents.sothoth.middlewares.source_refresh_middleware import (
    SourceRefreshMiddleware,
)
from src.agents.sothoth.middlewares.sources_middleware import (
    UnreadSearchResultsMiddleware,
)
from src.agents.sothoth.middlewares.tag_evidence_middleware import TagEvidenceMiddleware
from src.agents.sothoth.middlewares.tell_earlier_answer import tell_earlier_answer
from src.agents.sothoth.middlewares.tell_subject import tell_subject
from src.agents.sothoth.state import SothothAgentState, Wiki
from src.agents.sothoth.subagents import researcher_subagent
from src.agents.sothoth.tools import (
    BROWSER_TOOLS,
    EXPERIMENT_TOOLS,
    SOURCE_TOOLS,
    animate_maths_tool,
    declare_experiment_tool,
    draw_diagram_tool,
    draw_plot_tool,
    experiment_error,
    fetch_source_tool,
    find_images_tool,
    get_topic_levels_tool,
    mark_quiz_tool,
    note_tools,
    reuse_source_tool,
    run_experiment_tool,
    save_image_tool,
    search_source_tool,
    search_wiki_tool,
    source_tool_error,
    write_quiz_tool,
)
from src.agents.sothoth.tools.visuals import visual_error
from src.clients.crossref import crossref_retracted
from src.clients.errors import RunTokenRefused, RunTokenUnavailable
from src.clients.mcp import mcp_tool_error, read_tool
from src.clients.sandbox import BillSandbox, RunSandbox
from src.clients.zumi_api import RunTokenAuth
from src.core.config import Settings
from src.core.wiki import WIKI_PERMISSIONS
from src.features.approvals.shown import Shown, dump_shown
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources import SourceReader
from src.infrastructure.wiki import Checkout, unsaved_page


class Models(NamedTuple):
    main: Callable[[], BaseChatModel]
    """Makes the chat model sothoth and its subagents run on"""

    summarization: Callable[[], BaseChatModel]
    """Makes the chat model that summarizes its conversation"""

    router: Callable[[], Sequence[AgentMiddleware]]
    """Makes the middleware that picks the model of a run, none while it is off"""

    calls: Callable[[], Sequence[AgentMiddleware]]
    """Makes the middleware its and its subagents' model calls go through"""

    support: Callable[[], BaseChatModel]
    """Makes the chat model that checks whether the lines a claim cites support it"""

    note: Callable[[], BaseChatModel]
    """Makes the chat model that notes a page of a long source"""

    writer: Callable[[], BaseChatModel]
    """Makes the chat model that writes a section of a note"""

    label: Callable[[], BaseChatModel]
    """Makes the chat model that names a message's topics"""

    mark: Callable[[], BaseChatModel]
    """Makes the chat model that marks an open quiz answer"""

    diagrams: Callable[[], BaseChatModel]
    """Makes the chat model the diagrammer draws on"""


class Run(NamedTuple):
    id: UUID
    user_id: UUID

    tokens: RunTokenAuth | None
    """The run's tokens, none without an MCP server"""

    retains: bool
    """Whether it takes steers and keeps what the user said"""

    bill: BillSandbox
    """Bills a stopped sandbox to the run"""

    mcp_tools: Sequence[BaseTool]
    browser_tools: Sequence[BaseTool]
    reader: SourceReader
    crossref: httpx.AsyncClient

    checkout: Checkout | None
    """Its checkout of the user's wiki, none when the run has no wiki"""

    wiki: Wiki | None
    """The checkout with how to save it"""

    drawing: RunSandbox | None
    """Where diagrams are drawn, none without E2B or a wiki"""

    plotting: RunSandbox | None
    """Where plots and animations are drawn, none without E2B or a wiki"""

    lean_proofs: BaseTool | None
    """check_lean_proof, none without E2B"""


def build_agent(
    agent: Agent,
    settings: Settings,
    models: Models,
    run: Run,
    source_refresh: SourceRefreshMiddleware,
    sessions: async_sessionmaker[AsyncSession],
    slots: ExperimentSlots,
    steer: SteerMiddleware,
) -> CompiledStateGraph:
    """Builds sothoth's deep agent for run, with its tools, skills, limits and
    subagents"""
    reader, checkout = run.reader, run.checkout
    max_cited_lines = settings.citations.max_cited_lines
    web_search = [tool for tool in run.mcp_tools if tool.name == "web_search"]
    experiment_tools = (
        []
        if settings.e2b_api_key is None
        else [
            declare_experiment_tool(
                sessions, settings.experiments, settings.wiki, checkout, run.id
            ),
            run_experiment_tool(
                sessions,
                settings.experiments,
                settings.sandbox,
                settings.e2b_api_key,
                slots,
                run.id,
                run.bill,
            ),
        ]
    )
    visual_tools: list[BaseTool] = []
    if run.plotting is not None and checkout is not None:
        written: set[Path] = set()
        visual_tools = [
            draw_plot_tool(
                run.plotting.backend, checkout.path, settings.visuals, written
            ),
            animate_maths_tool(
                run.plotting.backend,
                checkout.path,
                settings.visuals,
                settings.maths,
                written,
            ),
        ]
    research_tools = [
        *run.browser_tools,
        fetch_source_tool(
            reader,
            settings.sources.page_chars,
            settings.sources.max_listed_pages,
            partial(
                crossref_retracted,
                run.crossref,
                settings.crossref.retraction_types,
                settings.crossref.timeout_s,
            ),
        ),
        reuse_source_tool(
            reader, settings.sources.page_chars, settings.sources.max_listed_pages
        ),
        search_source_tool(
            reader, settings.sources.passage_chars, settings.sources.search_results
        ),
        *(
            []
            if checkout is None
            else [search_wiki_tool(checkout, settings.wiki.search_limit)]
        ),
    ]
    tool_calls = [
        AssetImageMiddleware(
            None if run.tokens is None else run.tokens.read_upload, settings.pictures
        ),
        ToolErrorMiddleware(
            lambda error, request: {
                **dict.fromkeys(SOURCE_TOOLS, source_tool_error),
                **dict.fromkeys(EXPERIMENT_TOOLS, experiment_error),
                "draw_plot": visual_error,
                "animate_maths": visual_error,
            }.get(request.tool_call["name"], mcp_tool_error)(error, request),
            tools=[*run.mcp_tools, *experiment_tools, *SOURCE_TOOLS, *visual_tools],
        ),
        SendToolCallIdMiddleware([tool.name for tool in run.mcp_tools]),
        *(
            []
            if run.tokens is None
            else [
                ToolScopeMiddleware(
                    "browse",
                    BROWSER_TOOLS,
                    run.tokens.scope,
                    (RunTokenRefused, RunTokenUnavailable),
                )
            ]
        ),
        BrowserPageMiddleware(settings.browser.navigation_retry_s),
        UnreadSearchResultsMiddleware(reader),
    ]
    return builder.build_agent(
        agent,
        prompt=checks_prompt(
            max_cited_lines, settings.feature_flags.citation_support_check
        ),
        model=models.main(),
        recursion_limit=agent.profile.recursion_limit,
        summarization_model=models.summarization(),
        tools=[
            *research_tools,
            *(tool for tool in run.mcp_tools if tool.name != "web_search"),
            *(
                []
                if run.tokens is None or checkout is None
                else note_tools(
                    reader, checkout.path, models.writer, settings.wiki, max_cited_lines
                )
            ),
        ],
        skill_tools=[
            *web_search,
            *experiment_tools,
            *(
                []
                if checkout is None
                else [find_images_tool(reader), save_image_tool(reader)]
            ),
            *(
                []
                if run.drawing is None or checkout is None
                else [
                    draw_diagram_tool(
                        models.diagrams,
                        [model_retry_middleware(settings.model_retry)],
                        agent.profile.recursion_limit,
                        run.drawing.backend,
                        checkout.path,
                        settings.diagrams,
                    )
                ]
            ),
            *visual_tools,
            *([] if run.lean_proofs is None else [run.lean_proofs]),
            write_quiz_tool(
                sessions,
                run.user_id,
                run.id,
                reader,
                settings.quiz,
                max_cited_lines,
                models.label,
                settings.learner,
            ),
            mark_quiz_tool(
                sessions,
                partial(read_tool, settings.mcp, run.tokens, "hindsight_retain")
                if run.retains
                else None,
                run.user_id,
                models.mark,
                settings.quiz,
                settings.learner,
            ),
            get_topic_levels_tool(
                sessions, run.user_id, models.label, settings.learner
            ),
        ],
        middleware=[
            *([steer] if run.retains else []),
            source_refresh,
            HumanInTheLoopMiddleware(
                {
                    "write_research_plan": {
                        "allowed_decisions": ["approve", "edit", "reject"],
                        "description": dump_shown(
                            Shown(
                                None,
                                "Start the research with this plan, edit it "
                                "first, or discard it",
                            )
                        ),
                    }
                },
                interrupt_mode="per_call",
            ),
            tell_subject,
            tell_earlier_answer,
            *tool_calls,
            TagEvidenceMiddleware(reader, max_cited_lines),
            TodoListMiddleware(system_prompt=todos_prompt()),
            *([] if run.wiki is None else [NotesMiddleware(run.wiki)]),
            DeepResearchMiddleware(
                settings.deep_research,
                None
                if checkout is None
                else partial(unsaved_page, checkout, settings.wiki),
            ),
            ForceToolCallMiddleware(),
            ToolCallLimitMiddleware(
                tool_name="task",
                thread_limit=settings.deep_research.tasks_per_sub_question
                * settings.deep_research.max_subagents,
                exit_behavior="continue",
            ),
            ToolCallLimitMiddleware(
                tool_name="web_search",
                thread_limit=settings.research_limits.max_searches,
                exit_behavior="continue",
            ),
            *(
                ToolCallLimitMiddleware(
                    tool_name=tool,
                    thread_limit=settings.research_limits.max_page_reads,
                    exit_behavior="continue",
                )
                for tool in ("fetch_source", "browser_navigate")
            ),
            *models.router(),
        ],
        model_middleware=models.calls(),
        context_schema=ForceToolContext,
        state_schema=SothothAgentState,
        file_tools=["ls", "read_file", "edit_file", "delete", "glob", "grep"],
        subagents=[
            {
                **GENERAL_PURPOSE_SUBAGENT,
                "skills": ["/"],
                "middleware": [
                    create_summarization_middleware(
                        models.summarization(), StateBackend()
                    ),
                    *tool_calls,
                    *models.calls(),
                ],
            },
            researcher_subagent(
                models.main(),
                [*research_tools, *web_search],
                [
                    create_summarization_middleware(
                        models.summarization(), StateBackend()
                    ),
                    *tool_calls,
                ],
                settings.research_limits,
                max_cited_lines,
                models.calls(),
            ),
        ],
        routes={}
        if checkout is None or run.tokens is None
        else {
            "/wiki/": WikiFilesystemBackend(
                checkout, settings.wiki, run.tokens.wiki_access
            )
        },
        permissions=() if checkout is None else WIKI_PERMISSIONS,
    )
