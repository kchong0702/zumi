import subprocess
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any, override
from uuid import UUID

import httpx
import pytest
from deepagents.backends import FilesystemBackend
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain_core.language_models.base import LangSmithParams
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from z0_guardrail import AGENT_TRUST, Origin

from src.agents import build_agent, load_agents
from src.agents.sothoth.checks.citation_checker import (
    CheckSupport,
    CitationChecker,
    Results,
)
from src.agents.sothoth.graph import sothoth_graph
from src.agents.sothoth.middlewares.source_refresh_middleware import (
    SourceRefreshMiddleware,
)
from src.agents.sothoth.middlewares.sources_middleware import (
    UnreadSearchResultsMiddleware,
)
from src.agents.sothoth.state import SothothAgentState
from src.agents.sothoth.tools import (
    fetch_source_tool,
    note_tools,
    reuse_source_tool,
    search_source_tool,
    write_quiz_tool,
)
from src.agents.sothoth.tools.fetch_source import Retracted
from src.agents.sothoth.tools.write_page_note import write_page_note
from src.core.config import (
    CitationSettings,
    LearnerSettings,
    QuizSettings,
    SourceRefreshSettings,
    SourcesSettings,
    WikiSettings,
    get_settings,
)
from src.core.wiki import WIKI_PERMISSIONS
from src.features.experiments.repository import list_run_results
from src.infrastructure.sources import SourceReader
from src.infrastructure.sources.lines import source_id, text_sha256
from src.infrastructure.sources.reader import WriteNote
from src.infrastructure.wiki import Checkout, PagesFailedChecks
from tests.conftest import DATABASE_URL, USER, KeptUsage, ScriptedChatModel, topic_tags
from tests.infrastructure.sources.test_reader import ARTICLE, ARTICLE_LINES
from tests.infrastructure.sources.test_reuse import _run_of

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

PAGES: dict[str, bytes] = {
    "https://example.org/empty": b"",
    "https://example.org/data.json": b'{"a": "' + b"x" * 200 + b'"}',
    "https://example.org/pods": ARTICLE,
    "https://example.org/nodes": ARTICLE.replace(b"Pods", b"Nodes").replace(
        b'href="/pods"', b""
    ),
    "https://example.org/old-pods": ARTICLE.replace(b"Pods", b"Old pods").replace(
        b"<title>", b'<meta name="citation_doi" content="10.1000/old-pods"><title>'
    ),
}


def _call(name: str, call_id: str, **args: Any) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id}]
    )


def _planned(pods_id: str) -> list[AIMessage]:
    """Plans k8s/pods.md with one section on pods_id's line 2 and writes it"""
    return [
        _call(
            "plan_note",
            "call-plan",
            path="k8s/pods.md",
            title="Pods",
            sections=[
                {
                    "heading": "Containers",
                    "brief": "What a pod runs.",
                    "evidence": [f"{pods_id}:2"],
                }
            ],
        ),
        _call("write_section", "call-write", path="k8s/pods.md", heading="Containers"),
    ]


def _reader(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    write_note: WriteNote | None = None,
    page_chars: int = 80,
) -> SourceReader:
    return SourceReader(
        sessions,
        run_id,
        SourcesSettings(page_chars=page_chars),
        httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                headers={
                    "Content-Type": "application/json"
                    if request.url.path.endswith(".json")
                    else "text/html"
                },
                content=PAGES[str(request.url)],
            )
        ),
        lambda video, languages: pytest.fail("no video is read"),
        None,
        None,
        None,
        wiki,
        write_note,
    )


def web_search(query: str) -> tuple[str, dict[str, Any]]:
    """Stands in for the MCP server's web_search"""
    return "Two results.", {
        "structured_content": {
            "provider": "brave",
            "results": [
                {
                    "title": "Pods",
                    "url": "https://example.org/pods?utm_source=search",
                    "text": "A pod runs one or more containers.",
                    "isSnippet": True,
                },
                {"title": "Bad", "url": "ftp://example.org/x", "text": "x"},
            ],
        }
    }


FILE_TOOLS = ["ls", "read_file", "edit_file", "delete", "glob", "grep"]
"""Sothoth's file tools"""

NO_REPAIRS = CitationSettings(max_repairs=0)


def _wrapped(
    agent: CompiledStateGraph,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    reader: SourceReader,
    save: Callable[[], Awaitable[None]] | None = None,
    citations: CitationSettings = NO_REPAIRS,
    support: CheckSupport | None = None,
    results: Results | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    checkout: Checkout | None = None,
) -> CompiledStateGraph:
    """agent in Sothoth's graph, on a wiki at wiki, or checkout when given, that save
    saves, given one"""
    if save is not None and checkout is None:
        subprocess.run(["git", "init", "--quiet", str(wiki)], check=True)
    return sothoth_graph(
        agent,
        reader,
        CitationChecker(
            reader,
            support,
            results or partial(list_run_results, sessions, run_id),
            citations,
        ),
        SourceRefreshMiddleware(
            reader,
            sessions,
            run_id,
            WikiSettings(),
            wiki,
            SourceRefreshSettings(),
            "USD",
        ),
        None
        if save is None
        else {
            "checkout": checkout
            or Checkout(path=wiki, index=wiki / ".index", base=None),
            "settings": WikiSettings(),
            "save": save,
        },
        citations,
        None if support is None else citations.support_model,
    ).compile(checkpointer=checkpointer or InMemorySaver())


async def _run(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    prompt: str,
    replies: list[AIMessage],
    save: Callable[[], Awaitable[None]] | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    write_note: WriteNote | None = None,
    page_chars: int = 80,
    listed_pages: int = 100,
    usage: KeptUsage | None = None,
    section: str | None = None,
    citations: CitationSettings = NO_REPAIRS,
    retracted: Retracted | None = None,
) -> tuple[dict[str, Any], ScriptedChatModel]:
    settings = get_settings()
    reader = _reader(sessions, run_id, wiki, write_note, page_chars)
    model = ScriptedChatModel(replies=replies)
    snippets = UnreadSearchResultsMiddleware(reader)
    state = await _wrapped(
        build_agent(
            load_agents(settings.agents, settings.models)["sothoth"],
            model=model,
            recursion_limit=load_agents(settings.agents, settings.models)[
                "sothoth"
            ].profile.recursion_limit,
            tools=[
                fetch_source_tool(reader, page_chars, listed_pages, retracted),
                reuse_source_tool(reader, page_chars, listed_pages),
                search_source_tool(reader, 60, 2),
                StructuredTool.from_function(
                    web_search, response_format="content_and_artifact"
                ),
                write_quiz_tool(
                    sessions,
                    UUID(USER),
                    run_id,
                    reader,
                    QuizSettings(),
                    3,
                    lambda: ScriptedChatModel(replies=[topic_tags()]),
                    LearnerSettings(),
                ),
                *(
                    []
                    if section is None
                    else note_tools(
                        reader,
                        wiki,
                        lambda: ScriptedChatModel(replies=[AIMessage(section)]),
                        settings.wiki,
                        settings.citations.max_cited_lines,
                    )
                ),
            ],
            middleware=[snippets],
            subagents=[
                {**GENERAL_PURPOSE_SUBAGENT, "skills": ["/"], "middleware": [snippets]}
            ],
            routes={"/wiki/": FilesystemBackend(root_dir=wiki, virtual_mode=True)},
            permissions=WIKI_PERMISSIONS,
            state_schema=SothothAgentState,
            file_tools=FILE_TOOLS,
        ),
        sessions,
        run_id,
        wiki,
        reader,
        save,
        citations,
        checkpointer=checkpointer,
    ).ainvoke(
        {"messages": [HumanMessage(prompt)]},
        {
            "configurable": {"thread_id": "t"},
            "callbacks": [] if usage is None else [usage],
        },
    )
    return state, model


def _ledger(database: Engine) -> list[tuple[Any, ...]]:
    with database.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT kind, normalized_address, snapshot_id, "
                    "found_by = 'user', cited FROM research_reads "
                    "JOIN research_sources ON research_sources.id = source_id "
                    "JOIN research_source_versions USING (source_id, version) "
                    "JOIN research_snapshots ON research_snapshots.id = snapshot_id "
                    "ORDER BY research_reads.id"
                )
            )
        ]


async def test_fetch_source_lists_a_long_sources_pages_and_opens_one_by_its_start(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    state, model = await _run(
        sessions,
        run_id,
        tmp_path,
        "Compare https://example.org/pods with nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call("fetch_source", "call-2", url="https://example.org/pods", start=4),
            _call("fetch_source", "call-3", url="https://example.org/nodes"),
            AIMessage("Done."),
        ],
    )

    pods, _, nodes = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    pods_id = _ledger(database)[0][2]
    opened = model.requests[2][-1].text
    assert pods.text.startswith(
        f"Source {pods_id}, {len(ARTICLE_LINES)} lines, "
        f"{sum(map(len, ARTICLE_LINES))} characters, in 3 pages."
    )
    assert "<fetch_source untrusted>" in pods.text
    assert "Lines 4 to 6: (no note)" in pods.text
    assert "[2] A pod runs one or more containers." not in pods.text
    assert opened.startswith(f"Source {pods_id}, lines 4 to 6 of 9.")
    assert "[4] It shares a network." in opened
    assert "Call fetch_source again with start 7 for the rest." in opened
    assert state["pasted_links"] == ["https://example.org/pods"]
    assert [row[3] for row in _ledger(database)] == [True, False]
    assert nodes.status == "success"


async def test_a_source_that_fits_one_page_is_shown_whole(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "What is https://example.org/pods?",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage("Done."),
        ],
        page_chars=sum(map(len, ARTICLE_LINES)),
    )

    shown = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert "lines 1 to 9 of 9." in shown.text
    assert "[9]   name: web" in shown.text
    assert "for the rest" not in shown.text


async def test_a_long_sources_pages_are_noted_once_and_kept_with_its_snapshot(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    noted: list[str] = []

    async def write_note(page: str) -> str | None:
        noted.append(page)
        return None if page.startswith("spec") else f"Covers {page.split()[0]}."

    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Compare https://example.org/pods with nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call("fetch_source", "call-2", url="https://example.org/pods", start=4),
            _call("fetch_source", "call-3", url="https://example.org/nodes"),
            AIMessage(f"A pod shares a network [{pods_id}:4]."),
        ],
        write_note=write_note,
    )

    listed, opened, _ = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    with database.connect() as connection:
        kept = connection.execute(
            text(
                "SELECT snapshot_id, cited, page_notes FROM research_reads "
                "JOIN research_source_versions USING (source_id, version) "
                "JOIN research_snapshots ON research_snapshots.id = snapshot_id "
                "ORDER BY research_reads.id"
            )
        ).all()
    assert "Lines 1 to 3: Covers Pods." in listed.text
    assert "Lines 7 to 9: (no note)" in listed.text
    assert "[2] A pod runs one or more containers." not in listed.text
    assert "[4] It shares a network." in opened.text
    assert len(noted) == 6
    assert [tuple(row) for row in kept] == [
        (
            pods_id,
            True,
            [
                {"start": 1, "end": 3, "note": "Covers Pods."},
                {"start": 4, "end": 6, "note": "Covers It."},
                {"start": 7, "end": 9, "note": None},
            ],
        ),
        (
            kept[1][0],
            False,
            [
                {"start": 1, "end": 3, "note": "Covers Nodes."},
                {"start": 4, "end": 6, "note": "Covers It."},
                {"start": 7, "end": 9, "note": None},
            ],
        ),
    ]


async def test_a_page_list_shows_at_most_listed_pages_and_where_the_rest_start(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "What is https://example.org/pods?",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage("Done."),
        ],
        listed_pages=2,
    )

    listed = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert "in 3 pages." in listed.text
    assert "Only the first 2 pages are listed: the rest start at line 7." in (
        listed.text
    )
    assert "Lines 4 to 6: (no note)" in listed.text
    assert "Lines 7 to 9" not in listed.text


class _NoteModel(ScriptedChatModel):
    @override
    def _get_ls_params(
        self, stop: list[str] | None = None, **kwargs: Any
    ) -> LangSmithParams:
        return LangSmithParams(ls_provider="openai", ls_model_name="glm-5.3")


async def test_the_page_note_models_tokens_count_toward_the_research_calls_spend(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    usage = KeptUsage(get_settings().spend)
    note_model = _NoteModel(
        replies=[
            AIMessage(
                "Covers pods.",
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 5,
                    "total_tokens": 105,
                },
            )
        ]
    )

    await _run(
        sessions,
        run_id,
        tmp_path,
        "What is https://example.org/pods?",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage("Done."),
        ],
        write_note=partial(write_page_note, lambda: note_model),
        usage=usage,
    )

    assert len(note_model.requests) == 3
    assert [
        (call["model"], call["inputTokens"], call["outputTokens"])
        for call in usage.agent_usage()
    ] == [("gpt-6-luna", 0, 0), ("glm-5.3", 300, 15)]


async def test_search_source_shows_the_best_passages_with_their_line_numbers(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))

    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "What does https://example.org/pods say about networks?",
        [
            _call("search_source", "call-1", source_id=pods_id, query="network"),
            _call("fetch_source", "call-2", url="https://example.org/pods"),
            _call("search_source", "call-3", source_id=pods_id, query="network pod"),
            _call("search_source", "call-4", source_id=pods_id, query="kubelet"),
            AIMessage(f"A pod shares a network [{pods_id}:4]."),
        ],
    )

    unread, _, found, none = [
        m for m in state["messages"] if isinstance(m, ToolMessage)
    ]
    assert unread.status == "error"
    assert f"{pods_id} isn't a snapshot this research read" in unread.text
    assert "<search_source untrusted>" in found.text
    assert "[3] Dr. Smith wrote the first one in 2015!\n[4] It shares a network." in (
        found.text
    )
    assert "[1] Pods\n[2] A pod runs one or more containers." in found.text
    assert "[5]" not in found.text
    assert none.text == f"No line of {pods_id} has any word of 'kubelet'."


async def test_an_answer_that_saves_no_page_leaves_its_snapshots_out_of_the_wiki(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))

    async def save() -> None:
        pass

    _, model = await _run(
        sessions,
        run_id,
        tmp_path,
        "Compare pods with nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call("fetch_source", "call-2", url="https://example.org/nodes"),
            AIMessage(f"A pod runs containers [{pods_id}:2]."),
        ],
        save,
    )

    assert (
        "write or change a page only when the user's message asks you to save "
        "something in it" in model.requests[0][0].text
    )
    assert not list(tmp_path.rglob("*.md"))
    assert [(row[0], row[2] == pods_id, row[4]) for row in _ledger(database)] == [
        ("page", True, True),
        ("page", False, False),
    ]


async def test_a_page_the_call_saves_keeps_only_the_snapshots_it_cites_in_the_wiki(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    nodes_id = source_id(
        text_sha256("\n".join(line.replace("Pods", "Nodes") for line in ARTICLE_LINES))
    )
    section = f"A pod runs containers [{pods_id}:2]."

    await _run(
        sessions,
        run_id,
        tmp_path,
        "Save a note on pods, and tell me about nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call("fetch_source", "call-2", url="https://example.org/nodes"),
            *_planned(pods_id),
            AIMessage(f"Saved. A node shares a network [{nodes_id}:4]."),
        ],
        section=section,
    )

    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## Containers\n\n{section}\n"
    )
    assert [path.stem for path in (tmp_path / "sources").iterdir()] == [pods_id]
    assert [row[4] for row in _ledger(database)] == [True, True]


async def test_a_snapshot_only_an_answer_cited_is_reused_into_a_note_saved_later(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    snapshot = tmp_path / "sources" / f"{pods_id}.md"

    await _run(
        sessions,
        run_id,
        tmp_path,
        "What does a pod run?",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage(f"A pod runs containers [{pods_id}:2]."),
        ],
    )
    left_out = not snapshot.exists()
    state, _ = await _run(
        sessions,
        _run_of(database, USER),
        tmp_path,
        "Save that as a note.",
        [
            _call("reuse_source", "call-2", source_id=pods_id),
            *_planned(pods_id),
            AIMessage(f"Saved it in [[k8s/pods]] [{pods_id}:2]."),
        ],
        section=f"A pod runs containers [{pods_id}:2].",
    )

    reused = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert left_out
    assert reused.status == "success"
    assert "<reuse_source untrusted>" in reused.text
    assert snapshot.exists()


async def test_a_snapshot_only_a_quiz_cites_keeps_its_text_out_of_the_wiki(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    nodes_id = source_id(
        text_sha256("\n".join(line.replace("Pods", "Nodes") for line in ARTICLE_LINES))
    )

    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Quiz me on pods and nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call("fetch_source", "call-2", url="https://example.org/nodes"),
            _call(
                "write_quiz",
                "call-3",
                topic="Nodes",
                questions=[
                    {
                        "kind": "open",
                        "question": "What does a node share?",
                        "reference_answer": "A network.",
                        "citations": f"[{nodes_id}:4]",
                    }
                ],
            ),
            AIMessage(f"A pod runs containers [{pods_id}:2]. Your quiz is ready."),
        ],
    )

    assert [m.status for m in state["messages"] if isinstance(m, ToolMessage)] == [
        "success"
    ] * 3
    assert not list(tmp_path.rglob("*.md"))
    assert [row[4] for row in _ledger(database)] == [True, False]
    with database.connect() as connection:
        assert connection.execute(
            text(
                "SELECT quizzes.run_id, snapshot_id, line_start, line_end "
                "FROM quiz_citations JOIN quizzes ON quizzes.id = quiz_id "
                "JOIN research_source_versions USING (source_id, version)"
            )
        ).all() == [(run_id, nodes_id, 4, 4)]


async def test_web_search_results_are_recorded_as_partial_reads(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    await _run(
        sessions,
        run_id,
        tmp_path,
        "Find pods.",
        [_call("web_search", "call-1", query="pods"), AIMessage("Found.")],
    )

    assert _ledger(database) == [
        (
            "snippet",
            "https://example.org/pods",
            source_id(text_sha256("A pod runs one or more containers.")),
            False,
            False,
        )
    ]


def _mcp_search(query: str) -> tuple[str, dict[str, Any]]:
    """Stands in for the MCP server's web_search, with its answer's text as the MCP
    server writes it"""
    return AGENT_TRUST.wrap_untrusted(
        "web_search",
        "Results for: pods\nProvider: Brave\n"
        "\n1. Pods\nURL: https://example.org/pods?utm_source=search\nSnippet:\n"
        "A pod runs one or more containers.\n"
        "\n2. Nodes\nURL: https://example.org/nodes\nSnippet:\nA node runs pods.\n",
        Origin.OUTSIDE,
    ), {
        "structured_content": {
            "provider": "brave",
            "results": [
                {
                    "title": "Pods",
                    "url": "https://example.org/pods?utm_source=search",
                    "text": "A pod runs one or more containers.",
                    "isSnippet": True,
                },
                {
                    "title": "Nodes",
                    "url": "https://example.org/nodes",
                    "text": "A node runs pods.",
                    "isSnippet": True,
                },
            ],
        }
    }


async def test_web_search_leaves_out_the_results_this_research_already_read(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    reader = _reader(sessions, run_id, tmp_path)
    snippets = UnreadSearchResultsMiddleware(reader)
    state = await _wrapped(
        build_agent(
            load_agents(get_settings().agents, get_settings().models)["sothoth"],
            model=ScriptedChatModel(
                replies=[
                    _call("fetch_source", "call-1", url="https://example.org/pods"),
                    _call("web_search", "call-2", query="pods"),
                    AIMessage("Found."),
                ]
            ),
            recursion_limit=load_agents(get_settings().agents, get_settings().models)[
                "sothoth"
            ].profile.recursion_limit,
            tools=[
                fetch_source_tool(reader, 80, 100),
                StructuredTool.from_function(
                    _mcp_search,
                    name="web_search",
                    response_format="content_and_artifact",
                ),
            ],
            middleware=[snippets],
            subagents=[
                {**GENERAL_PURPOSE_SUBAGENT, "skills": ["/"], "middleware": [snippets]}
            ],
            routes={"/wiki/": FilesystemBackend(root_dir=tmp_path, virtual_mode=True)},
            permissions=WIKI_PERMISSIONS,
        ),
        sessions,
        run_id,
        tmp_path,
        reader,
    ).ainvoke(
        {"messages": [HumanMessage("Find pods.")]}, {"configurable": {"thread_id": "t"}}
    )

    searched = state["messages"][4]
    assert isinstance(searched, ToolMessage)
    assert searched.text == (
        AGENT_TRUST.wrap_untrusted(
            "web_search",
            "Results for: pods\nProvider: Brave\n"
            "\n1. Nodes\nURL: https://example.org/nodes\nSnippet:\nA node runs pods.\n",
            Origin.OUTSIDE,
        )
        + "\nLeft out 1 of the results: you already read their pages in this research."
    )
    assert [
        hit["title"] for hit in searched.artifact["structured_content"]["results"]
    ] == ["Nodes"]
    assert [row[:2] for row in _ledger(database)] == [
        ("page", "https://example.org/pods"),
        ("snippet", "https://example.org/nodes"),
    ]


async def test_the_agent_cannot_write_into_the_wikis_sources(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    (tmp_path / "Sources").mkdir()
    (tmp_path / "Sources/src_000000000000.md").write_text("[1] Read.")
    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Fake a source.",
        [
            _call(
                "edit_file",
                "call-1",
                file_path="/wiki/Sources/src_000000000000.md",
                old_string="[1] Read.",
                new_string="[1] Made up.",
            ),
            AIMessage("Tried."),
        ],
    )

    refused = state["messages"][2]
    assert isinstance(refused, ToolMessage)
    assert "denied" in refused.text.lower()
    assert (tmp_path / "Sources/src_000000000000.md").read_text() == "[1] Read."


async def test_a_source_that_cannot_be_read_reaches_the_model_as_an_error(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Read these.",
        [
            _call("fetch_source", "call-1", url="https://example.org/empty"),
            _call("fetch_source", "call-2", url="http://[server-ip]:8080/api"),
            AIMessage("Neither could be read."),
        ],
    )

    empty, placeholder = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    assert (empty.status, empty.text) == (
        "error",
        (
            "https://example.org/empty shows no text without JavaScript, and this run has "
            "no sandbox to run it in"
        ),
    )
    assert placeholder.status == "error"
    assert "is not a valid address" in placeholder.text
    assert _ledger(database) == []


async def test_a_line_longer_than_a_page_is_shown_cut(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Read the data.",
        [
            _call("fetch_source", "call-1", url="https://example.org/data.json"),
            AIMessage("Done."),
        ],
    )

    shown = next(m for m in state["messages"] if isinstance(m, ToolMessage))
    assert f'[1] {{"a": "{"x" * 73} (cut: the line has 209 characters)' in shown.text


async def test_a_source_the_task_subagent_cannot_read_reaches_it_as_an_error(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    state, model = await _run(
        sessions,
        run_id,
        tmp_path,
        "Delegate it.",
        [
            _call(
                "task",
                "call-1",
                description="Read https://example.org/empty",
                subagent_type="general-purpose",
            ),
            _call("fetch_source", "call-2", url="https://example.org/empty"),
            AIMessage("It could not be read."),
            AIMessage("The page could not be read."),
        ],
    )

    assert "shows no text without JavaScript" in model.requests[2][-1].text
    assert state["messages"][-1].text == "The page could not be read."


async def test_a_link_the_task_subagent_reads_is_the_users_and_dropped_uncited(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    await _run(
        sessions,
        run_id,
        tmp_path,
        "Delegate reading https://example.org/nodes.",
        [
            _call(
                "task",
                "call-1",
                description="Read https://example.org/nodes",
                subagent_type="general-purpose",
            ),
            _call("fetch_source", "call-2", url="https://example.org/nodes"),
            AIMessage("Nodes run pods."),
            AIMessage("Nodes run pods."),
        ],
    )

    assert not list((tmp_path / "sources").iterdir())
    assert [(row[0], row[3], row[4]) for row in _ledger(database)] == [
        ("page", True, False)
    ]


async def test_research_calls_in_one_run_share_its_reads(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    await _run(
        sessions,
        run_id,
        tmp_path / "a",
        "Read pods.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage(f"A pod runs containers [{pods_id}:2]."),
        ],
    )
    await _run(
        sessions,
        run_id,
        tmp_path / "b",
        "Read pods and nodes.",
        [
            _call("fetch_source", "call-1", url="https://example.org/nodes"),
            _call("fetch_source", "call-2", url="https://example.org/pods"),
            AIMessage("Nothing to cite."),
        ],
    )

    assert [(row[2] == pods_id, row[4]) for row in _ledger(database)] == [
        (True, True),
        (False, False),
    ]


async def test_a_snapshot_cited_after_a_failed_page_check_is_kept(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    snapshot_at_save: list[bool] = []

    async def save() -> None:
        snapshot_at_save.append((tmp_path / "sources" / f"{pods_id}.md").exists())
        if len(snapshot_at_save) == 1:
            raise PagesFailedChecks({"k8s/pods.md": ["it fails a check"]})

    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/pods.md").write_text("# Pods\n\nPods run containers.\n")
    await _run(
        sessions,
        run_id,
        tmp_path,
        "Read pods.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            _call(
                "edit_file",
                "call-2",
                file_path="/wiki/k8s/pods.md",
                old_string="run containers.",
                new_string="run many containers.",
            ),
            AIMessage("Pods run containers."),
            *_planned(pods_id),
            AIMessage(f"Pods run containers [{pods_id}:2]."),
        ],
        save,
        citations=CitationSettings(),
        section=f"A pod runs containers [{pods_id}:2].",
    )

    assert snapshot_at_save == [False, True]
    assert [row[4] for row in _ledger(database)] == [True]


async def test_a_snapshot_an_earlier_answer_of_the_call_cited_keeps_its_text(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    saves: list[None] = []

    async def save() -> None:
        saves.append(None)
        if len(saves) == 1:
            raise PagesFailedChecks({"k8s/pods.md": ["it fails a check"]})

    await _run(
        sessions,
        run_id,
        tmp_path,
        "Read pods.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage(f"Pods run containers [{pods_id}:2]."),
            AIMessage("Fixed the page."),
        ],
        save,
    )

    assert not (tmp_path / "sources" / f"{pods_id}.md").exists()
    assert [row[4] for row in _ledger(database)] == [True]


async def test_a_later_run_on_the_thread_reads_its_sources_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    pods_id = source_id(text_sha256("\n".join(ARTICLE_LINES)))
    saver = InMemorySaver()

    await _run(
        sessions,
        run_id,
        tmp_path,
        "Read pods.",
        [
            _call("fetch_source", "call-1", url="https://example.org/pods"),
            AIMessage(f"A pod runs containers [{pods_id}:2]."),
        ],
        checkpointer=saver,
    )
    await _run(
        sessions,
        _run_of(database, USER),
        tmp_path,
        "Read pods and nodes again.",
        [
            _call("fetch_source", "call-2", url="https://example.org/pods"),
            _call("fetch_source", "call-3", url="https://example.org/nodes"),
            AIMessage("Nothing to cite."),
        ],
        checkpointer=saver,
    )

    assert [(row[2] == pods_id, row[4]) for row in _ledger(database)] == [
        (True, True),
        (True, False),
        (False, False),
    ]


async def test_a_paper_crossref_records_retracted_is_read_with_a_notice_saying_so(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    asked: list[str] = []

    async def retracted(doi: str) -> bool | None:
        asked.append(doi)
        return True

    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Read these.",
        [
            _call("fetch_source", "call-old", url="https://example.org/old-pods"),
            _call("fetch_source", "call-pods", url="https://example.org/pods"),
            AIMessage("Read."),
        ],
        page_chars=2000,
        retracted=retracted,
    )

    results = {
        message.tool_call_id: message.text
        for message in state["messages"]
        if isinstance(message, ToolMessage)
    }
    notice = "Crossref records this paper, DOI 10.1000/old-pods, as retracted"
    assert notice in results["call-old"]
    assert "Crossref" not in results["call-pods"]
    assert asked == ["10.1000/old-pods"]


async def test_a_paper_whose_retraction_lookup_fails_is_read_without_a_notice(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    async def retracted(doi: str) -> bool | None:
        raise httpx.ConnectError("Crossref is down")

    state, _ = await _run(
        sessions,
        run_id,
        tmp_path,
        "Read this.",
        [
            _call("fetch_source", "call-old", url="https://example.org/old-pods"),
            AIMessage("Read."),
        ],
        page_chars=2000,
        retracted=retracted,
    )

    [result] = [
        message for message in state["messages"] if isinstance(message, ToolMessage)
    ]
    assert result.status == "success"
    assert "Crossref" not in result.text
