import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
from pathlib import Path
from uuid import UUID

import structlog
from deepagents.backends import FilesystemBackend, StateBackend
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from deepagents.middleware.summarization import create_summarization_middleware
from dependency_injector import containers, providers
from langchain.agents.middleware import (
    AgentMiddleware,
    HumanInTheLoopMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import (
    Agent,
    build_agent,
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
from src.agents.research_off import ResearchOffMiddleware
from src.agents.sothoth.check_support import check_support
from src.agents.sothoth.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.deep_research import DeepResearchMiddleware
from src.agents.sothoth.grader import GraderMiddleware
from src.agents.sothoth.note_plan_middleware import NotePlanMiddleware
from src.agents.sothoth.notes_middleware import NotesMiddleware
from src.agents.sothoth.redo_edit import redo_edit
from src.agents.sothoth.release_answer import release_answer
from src.agents.sothoth.research_limits_middleware import (
    QuickSearchLimitMiddleware,
    ResearchLimitsMiddleware,
)
from src.agents.sothoth.researcher import FindingsMiddleware, researcher_subagent
from src.agents.sothoth.source_refresh_middleware import SourceRefreshMiddleware
from src.agents.sothoth.sources_middleware import (
    CitedReadsMiddleware,
    SnippetsMiddleware,
    SourceListMiddleware,
    SourcesMiddleware,
)
from src.agents.sothoth.spend_limit_middleware import (
    SpendLimitMiddleware,
    daily_limit_answer,
    spent_today,
)
from src.agents.sothoth.tell_earlier_answer import tell_earlier_answer
from src.agents.sothoth.tell_subject import tell_subject
from src.agents.sothoth.tool_scope_middleware import ToolScopeMiddleware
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
    mark_quiz_tool,
    open_browser,
    open_lean_proofs,
    reuse_source_tool,
    run_experiment_tool,
    save_image_tool,
    search_source_tool,
    search_wiki_tool,
    source_tool_error,
    write_quiz_tool,
)
from src.agents.sothoth.visuals import visual_error
from src.agents.sothoth.wiki_first_middleware import WikiFirstMiddleware
from src.agents.sothoth.wiki_middleware import (
    UntrustedWikiMiddleware,
    WikiMiddleware,
)
from src.agents.sothoth.write_page_note import write_page_note
from src.agents.steer import SteerMiddleware
from src.agents.untrusted import untrusted_results
from src.app.agui import Executable
from src.app.preferences import RESEARCH, get_preferences
from src.clients.crossref import crossref_client, crossref_retracted
from src.clients.errors import WikiAccessUnavailable
from src.clients.llm_providers import llm_provider
from src.clients.mcp import load_tools, mcp_tool_error
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth
from src.core.config import (
    BrowserCommand,
    BrowserServer,
    CompletionGateSettings,
    CrossrefSettings,
    DeepResearchSettings,
    DiagramSettings,
    E2BBrowser,
    ExperimentSettings,
    JudgeSettings,
    LearnerSettings,
    MathsSettings,
    McpSettings,
    PicturesSettings,
    QuickResearchSettings,
    QuizSettings,
    SandboxSettings,
    Settings,
    SourceRefreshSettings,
    SourcesSettings,
    SpendSettings,
    VisualsSettings,
    WikiSettings,
)
from src.core.wiki import WIKI_PERMISSIONS
from src.features.experiments.repository import list_run_results
from src.features.runs.repository import get_run_spend
from src.features.runs.usage import save_sandbox
from src.features.threads.enums import ThreadKind
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.sources import (
    PublicTransport,
    SourceReader,
    visuals_traced,
    youtube_transcript,
)
from src.infrastructure.wiki import (
    Checkout,
    WikiFailed,
    fetch_media,
    open_checkout,
    page_checks,
    save_checkout,
    unsaved_page,
    user_lines,
    written_pages,
)


@asynccontextmanager
async def open_sothoth(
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
    browser: BrowserCommand | BrowserServer | E2BBrowser,
    mcp: McpSettings,
    wiki: WikiSettings,
    merge_model: Callable[[], BaseChatModel],
    sessions: async_sessionmaker[AsyncSession],
    sources: SourcesSettings,
    sandbox: SandboxSettings,
    e2b_api_key: SecretStr | None,
    gate: CompletionGateSettings,
    support_model: Callable[[], BaseChatModel],
    note_model: Callable[[], BaseChatModel],
    writer_model: Callable[[], BaseChatModel],
    memory: MemoryStore | None,
    store: Callable[[], BaseStore],
    label_model: Callable[[], BaseChatModel],
    learner: LearnerSettings,
    mark_model: Callable[[], BaseChatModel],
    quiz: QuizSettings,
    crossref: CrossrefSettings,
    deep_research: DeepResearchSettings,
    quick_research: QuickResearchSettings,
    spend: SpendSettings,
    grader: JudgeSettings | None,
    grader_model: Callable[[], BaseChatModel],
    experiments: ExperimentSettings,
    slots: ExperimentSlots,
    diagrams: DiagramSettings,
    pictures: PicturesSettings,
    visuals: VisualsSettings,
    maths: MathsSettings,
    refresh: SourceRefreshSettings,
    retains: bool = True,
) -> AsyncIterator[CompiledStateGraph]:
    """Builds sothoth for one run: a browser, fetch_source, the MCP server's web_search
    and the experiment tools offered by skill, a checkout of the user's wiki that is
    saved when it ends, the drawer, offered by skill with a wiki and E2B, draw_plot and
    animate_maths offered by skill when E2B can draw, with the wiki notes written from a
    plan a section at a time by the writer, deep research, the completion gate, whose
    answer the client gets whole once it ends, and, when there is a grader, the grading
    of deep research reports, and the user's memories that match the question, kept from
    the turn only when it retains, and how well they know the question's topics, whose
    claims it records only then, the quiz skill's tools and, with an E2B key, Lean
    proofs, offered by skill, quick and deep research's limits, the user's own spend
    limits and, only when it retains, the user's messages sent to steer the run; while
    the user has Research off, only refresh runs"""
    preferences = await get_preferences(store(), user_id)
    spend = preferences.limited(spend)
    bill = partial(save_sandbox, sessions, spend, user_id, run_id)
    loaded_tools = await load_tools(
        mcp,
        run_tokens,
        {
            *BROWSER_TOOLS,
            *EXPERIMENT_TOOLS,
            "fetch_source",
            "reuse_source",
            "search_source",
            "find_images",
            "save_image",
            "draw_plot",
            "animate_maths",
            "check_lean_proof",
        },
        [untrusted_results],
    )
    mcp_tools = [tool for tool in loaded_tools if tool.name == "web_search"]
    async with AsyncExitStack() as stack:
        stops: list[asyncio.Task[None]] = []
        stack.push_async_callback(lambda: asyncio.shield(asyncio.gather(*stops)))
        checkout: Checkout | None = None
        if run_tokens is not None:
            try:
                checkout = await stack.enter_async_context(
                    open_checkout(wiki, run_tokens.wiki_access)
                )
            except (WikiAccessUnavailable, WikiFailed):
                structlog.stdlib.get_logger().warning(
                    "the run runs without the wiki: cloning it failed", exc_info=True
                )
        browser_tools = await stack.enter_async_context(
            open_browser(browser, run_id, bill, stops)
        )
        extraction = (
            None
            if e2b_api_key is None
            else await stack.enter_async_context(
                open_sandbox(
                    sandbox,
                    sandbox.extract_template,
                    e2b_api_key,
                    run_id,
                    bill,
                    stops=stops,
                )
            )
        )
        transport = PublicTransport()
        crossref_api = await stack.enter_async_context(
            crossref_client(crossref, sources.user_agent)
        )
        experiment_tools = (
            []
            if e2b_api_key is None
            else [
                declare_experiment_tool(sessions, experiments, wiki, checkout, run_id),
                run_experiment_tool(
                    sessions, experiments, sandbox, e2b_api_key, slots, run_id, bill
                ),
            ]
        )
        drawing = (
            None
            if e2b_api_key is None or checkout is None
            else await stack.enter_async_context(
                open_sandbox(
                    sandbox,
                    sandbox.draw_template,
                    e2b_api_key,
                    run_id,
                    bill,
                    stops=stops,
                )
            )
        )
        visual_tools: list[BaseTool] = []
        if e2b_api_key is not None and checkout is not None:
            plotting = await stack.enter_async_context(
                open_sandbox(
                    sandbox.model_copy(update={"internet": False}),
                    sandbox.visuals_template,
                    e2b_api_key,
                    run_id,
                    bill,
                    stops=stops,
                )
            )
            written: set[Path] = set()
            visual_tools = [
                draw_plot_tool(plotting.backend, checkout.path, visuals, written),
                animate_maths_tool(
                    plotting.backend, checkout.path, visuals, maths, written
                ),
            ]
        lean_proofs = (
            None
            if e2b_api_key is None
            else await stack.enter_async_context(
                open_lean_proofs(sandbox, e2b_api_key, run_id, bill, stops)
            )
        )
        reader = SourceReader(
            sessions,
            run_id,
            sources,
            transport,
            youtube_transcript,
            None if extraction is None else extraction.backend,
            None if run_tokens is None else run_tokens.store_source,
            None if run_tokens is None else run_tokens.read_upload,
            None if checkout is None else checkout.path,
            partial(write_page_note, note_model),
        )
        stack.push_async_callback(reader.aclose)
        shows_pictures = (
            []
            if run_tokens is None
            else [PicturesMiddleware(run_tokens.read_upload, pictures)]
        )
        tool_calls = [
            ToolErrorMiddleware(
                lambda error, request: {
                    **dict.fromkeys(SOURCE_TOOLS, source_tool_error),
                    **dict.fromkeys(EXPERIMENT_TOOLS, experiment_error),
                    "draw_plot": visual_error,
                    "animate_maths": visual_error,
                }.get(request.tool_call["name"], mcp_tool_error)(error, request),
                tools=[*mcp_tools, *experiment_tools, *SOURCE_TOOLS, *visual_tools],
            ),
            *(
                []
                if run_tokens is None
                else [ToolScopeMiddleware("browse", BROWSER_TOOLS, run_tokens)]
            ),
            *(
                []
                if run_tokens is None or checkout is None
                else [
                    WikiFirstMiddleware(partial(user_lines, wiki, checkout.path)),
                    UntrustedWikiMiddleware(
                        partial(fetch_media, checkout, wiki, run_tokens.wiki_access)
                    ),
                    NotePlanMiddleware(
                        reader,
                        checkout.path,
                        writer_model,
                        wiki,
                        gate.max_cited_lines,
                    ),
                ]
            ),
            SnippetsMiddleware(reader),
        ]
        notes = (
            None
            if checkout is None
            else NotesMiddleware(checkout.path, wiki.notes_max_chars)
        )
        run_spent = partial(get_run_spend, sessions, run_id, spend.currency)
        spent = partial(spent_today, sessions, user_id, spend.currency)
        research_tools = [
            *browser_tools,
            fetch_source_tool(reader, sources.page_chars, sources.max_listed_pages),
            reuse_source_tool(reader, sources.page_chars, sources.max_listed_pages),
            search_source_tool(reader, sources.passage_chars, sources.search_results),
            *(
                []
                if checkout is None
                else [search_wiki_tool(checkout, wiki.search_limit)]
            ),
        ]
        yield (
            build_agent(
                agent,
                model=model(),
                recursion_limit=recursion_limit,
                summarization_model=summarization_model(),
                tools=research_tools,
                skill_tools=[
                    *mcp_tools,
                    *experiment_tools,
                    *(
                        []
                        if checkout is None
                        else [find_images_tool(reader), save_image_tool(reader)]
                    ),
                    *(
                        []
                        if drawing is None or checkout is None
                        else [
                            draw_diagram_tool(
                                model,
                                [*model_router(), *model_middleware()],
                                recursion_limit,
                                drawing.backend,
                                checkout.path,
                                diagrams,
                            )
                        ]
                    ),
                    *visual_tools,
                    *([] if lean_proofs is None else [lean_proofs]),
                    write_quiz_tool(
                        sessions, user_id, run_id, reader, quiz, gate.max_cited_lines
                    ),
                    mark_quiz_tool(
                        sessions,
                        store,
                        user_id,
                        mark_model,
                        quiz,
                        learner,
                        memory,
                    ),
                ],
                middleware=[
                    *([SteerMiddleware()] if retains else []),
                    release_answer,
                    SourceListMiddleware(reader),
                    CitedReadsMiddleware(reader),
                    SourceRefreshMiddleware(
                        reader,
                        sessions,
                        run_id,
                        wiki,
                        None if checkout is None else checkout.path,
                        None if notes is None else notes.shown,
                        refresh,
                        spend.currency,
                        spend.run_limit,
                        run_spent,
                    ),
                    HumanInTheLoopMiddleware(
                        {
                            "write_research_plan": {
                                "allowed_decisions": [
                                    "approve",
                                    "edit",
                                    "reject",
                                    "respond",
                                ],
                                "description": "Start the research with this plan, edit "
                                "it first, say what should change, or discard it",
                            }
                        },
                        interrupt_mode="per_call",
                    ),
                    tell_subject,
                    tell_earlier_answer,
                    *shows_pictures,
                    *tool_calls,
                    FindingsMiddleware(reader, gate.max_cited_lines),
                    *(
                        []
                        if run_tokens is None or checkout is None or notes is None
                        else [
                            notes,
                            WikiMiddleware(
                                partial(
                                    save_checkout,
                                    checkout,
                                    wiki,
                                    run_tokens.wiki_access,
                                    partial(redo_edit, merge_model, checkout.path),
                                    (
                                        *page_checks(maths),
                                        partial(
                                            visuals_traced,
                                            sessions,
                                            run_id,
                                            sources,
                                            transport,
                                        ),
                                    ),
                                    wiki.commit_message,
                                ),
                                wiki.max_save_repairs,
                                notes.saved,
                                notes.unsaved,
                            ),
                        ]
                    ),
                    SourcesMiddleware(reader),
                    *(
                        []
                        if grader is None
                        else [
                            GraderMiddleware(
                                reader,
                                grader_model,
                                grader.name,
                                deep_research.max_grades,
                                gate.max_answer_chars,
                            )
                        ]
                    ),
                    CompletionGateMiddleware(
                        reader,
                        partial(check_support, support_model),
                        partial(
                            crossref_retracted,
                            crossref_api,
                            crossref.retraction_types,
                            crossref.timeout_s,
                        ),
                        partial(list_run_results, sessions, run_id),
                        gate,
                        None
                        if checkout is None
                        else partial(written_pages, checkout, wiki),
                    ),
                    DeepResearchMiddleware(
                        deep_research,
                        None
                        if checkout is None
                        else partial(unsaved_page, checkout, wiki),
                    ),
                    *(
                        [ResearchOffMiddleware()]
                        if RESEARCH in preferences.capabilities_off
                        else []
                    ),
                    SpendLimitMiddleware(sessions, user_id, run_id, spend),
                    *(
                        []
                        if memory is None
                        else [MemoryRecallMiddleware(memory, user_id)]
                    ),
                    *(
                        [MemoryRetainMiddleware(memory, user_id, run_id)]
                        if memory is not None and retains
                        else []
                    ),
                    LearnerMiddleware(
                        store(),
                        user_id,
                        label_model,
                        learner,
                        claims=retains,
                        explains=True,
                    ),
                    ResearchLimitsMiddleware(
                        quick_research,
                        deep_research,
                        spend,
                        run_spent,
                        spent,
                    ),
                    QuickSearchLimitMiddleware(quick_research),
                    *model_router(),
                ],
                model_middleware=model_middleware(),
                subagents=[
                    {
                        **GENERAL_PURPOSE_SUBAGENT,
                        "skills": ["/"],
                        "middleware": [
                            create_summarization_middleware(
                                summarization_model(), StateBackend()
                            ),
                            *shows_pictures,
                            *tool_calls,
                            *model_middleware(),
                        ],
                    },
                    researcher_subagent(
                        model(),
                        [
                            *research_tools,
                            *(tool for tool in mcp_tools if tool.name == "web_search"),
                        ],
                        [
                            create_summarization_middleware(
                                summarization_model(), StateBackend()
                            ),
                            *shows_pictures,
                            *(
                                middleware
                                for middleware in tool_calls
                                if not isinstance(
                                    middleware,
                                    (WikiFirstMiddleware, NotePlanMiddleware),
                                )
                            ),
                        ],
                        deep_research,
                        gate.max_cited_lines,
                        spend,
                        run_spent,
                        spent,
                        model_middleware(),
                    ),
                ],
                routes={}
                if checkout is None
                else {
                    "/wiki/": FilesystemBackend(
                        root_dir=checkout.path, virtual_mode=True
                    )
                },
                permissions=() if checkout is None else WIKI_PERMISSIONS,
            )
            .copy(update={"checkpointer": checkpointer()})
            .with_config(metadata={"emit-messages": False})
        )


async def refuse_decision(
    user_id: UUID,
    sessions: async_sessionmaker[AsyncSession],
    store: Callable[[], BaseStore],
    spend: SpendSettings,
) -> str | None:
    """The reply to user_id's decision on a plan at their daily limit, none under it or
    while they have Research off"""
    preferences = await get_preferences(store(), user_id)
    if RESEARCH in preferences.capabilities_off:
        return None
    return await daily_limit_answer(sessions, user_id, preferences.limited(spend))


class SothothContainer(containers.DeclarativeContainer):
    settings = providers.Dependency(instance_of=Settings)
    """The app's settings"""

    registry = providers.Dependency(instance_of=dict)
    """Every registered agent, by name"""

    checkpointer = providers.Dependency()
    """Where the agent keeps its conversations"""

    sessions = providers.Dependency(instance_of=async_sessionmaker)
    """Sessions on the harness's own tables, which hold the sources ledger"""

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

    mark_model = providers.Factory(
        llm_provider,
        settings.provided.quiz.mark_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.quiz.mark_reasoning_effort,
        max_tokens=settings.provided.quiz.mark_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that marks an open quiz answer against its reference"""

    experiment_slots = providers.Dependency(instance_of=ExperimentSlots)
    """The experiments this process runs, by who runs them"""

    model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["sothoth"].reasoning_effort,
        max_tokens=registry.provided["sothoth"].max_tokens,
        gateway=settings.provided.model_gateway,
        max_retries=0,
    )
    """A new chat model for sothoth's model"""

    summarization_model = providers.Factory(
        llm_provider,
        registry.provided["sothoth"].model,
        models=settings.provided.models,
        reasoning_effort=registry.provided["sothoth"].reasoning_effort,
        max_tokens=registry.provided["sothoth"].max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model for sothoth's model that summarizes its
    conversation"""

    model_router = providers.Factory(
        model_router_middleware,
        registry.provided["sothoth"],
        named_model,
        settings.provided.model_router,
        classifier_model,
        settings.provided.models,
    )
    """New middleware that picks the model sothoth runs on for a run, none while
    [model_router] is off"""

    model_middleware = providers.Factory(
        model_call_middleware,
        registry.provided["sothoth"],
        named_model,
        settings.provided.model_retry,
    )
    """New middleware that sothoth's and its subagents' model calls go through"""

    merge_model = providers.Factory(
        llm_provider,
        settings.provided.wiki.merge_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.wiki.merge_reasoning_effort,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that redoes a run's wiki edit on a page another edit changed on
    the same lines"""

    support_model = providers.Factory(
        llm_provider,
        settings.provided.completion_gate.support_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.completion_gate.support_reasoning_effort,
        max_tokens=settings.provided.completion_gate.support_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that checks whether the source lines a claim cites support
    it"""

    note_model = providers.Factory(
        llm_provider,
        settings.provided.sources.note_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.sources.note_reasoning_effort,
        max_tokens=settings.provided.sources.note_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that notes a page of a long source"""

    writer_model = providers.Factory(
        llm_provider,
        settings.provided.wiki.writer_model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.wiki.writer_reasoning_effort,
        max_tokens=settings.provided.wiki.writer_max_tokens,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model that writes a section of a note from the lines its plan gives
    it"""

    grader_model = providers.Factory(
        llm_provider,
        settings.provided.grader.model,
        models=settings.provided.models,
        reasoning_effort=settings.provided.grader.reasoning_effort,
        gateway=settings.provided.model_gateway,
    )
    """A new chat model of the judge that grades deep research reports"""

    agent_executable = providers.Singleton(
        Executable,
        name="sothoth",
        model_provider=registry.provided["sothoth"].model_provider,
        thread_kinds=frozenset(
            {ThreadKind.note, ThreadKind.research, ThreadKind.background}
        ),
        shared_state={"notes": "saved_notes"},
        answer_name="sothoth",
        decision_refusal=providers.Factory(
            partial,
            refuse_decision,
            sessions=sessions,
            store=store.provider,
            spend=settings.provided.spend,
        ),
        open_graph=providers.Factory(
            partial,
            open_sothoth,
            agent=registry.provided["sothoth"],
            model=model.provider,
            summarization_model=summarization_model.provider,
            model_router=model_router.provider,
            model_middleware=model_middleware.provider,
            recursion_limit=registry.provided["sothoth"].profile.recursion_limit,
            checkpointer=checkpointer.provider,
            browser=settings.provided.browser_connection,
            mcp=settings.provided.mcp,
            wiki=settings.provided.wiki,
            merge_model=merge_model.provider,
            sessions=sessions,
            sources=settings.provided.sources,
            sandbox=settings.provided.sandbox,
            e2b_api_key=settings.provided.e2b_api_key,
            gate=settings.provided.completion_gate,
            support_model=support_model.provider,
            note_model=note_model.provider,
            writer_model=writer_model.provider,
            memory=memory,
            store=store.provider,
            label_model=label_model,
            learner=settings.provided.learner,
            mark_model=mark_model.provider,
            quiz=settings.provided.quiz,
            crossref=settings.provided.crossref,
            deep_research=settings.provided.deep_research,
            quick_research=settings.provided.quick_research,
            spend=settings.provided.spend,
            grader=settings.provided.grader,
            grader_model=grader_model.provider,
            experiments=settings.provided.experiments,
            slots=experiment_slots,
            diagrams=settings.provided.diagrams,
            pictures=settings.provided.pictures,
            visuals=settings.provided.visuals,
            maths=settings.provided.maths,
            refresh=settings.provided.source_refresh,
        ),
    )
    """sothoth served over AG-UI, built for each run"""
