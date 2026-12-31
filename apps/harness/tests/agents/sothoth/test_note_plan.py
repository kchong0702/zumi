from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, override
from uuid import UUID

import pytest
from deepagents.backends import FilesystemBackend
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatResult
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth.middlewares.deep_research import DeepResearchMiddleware
from src.agents.sothoth.middlewares.sources_middleware import (
    UnreadSearchResultsMiddleware,
    without_source_list,
)
from src.agents.sothoth.middlewares.tag_evidence_middleware import TagEvidenceMiddleware
from src.agents.sothoth.state import SothothAgentState
from src.agents.sothoth.subagents import researcher_subagent
from src.agents.sothoth.tools import fetch_source_tool, note_tools
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    ResearchLimitSettings,
    WikiSettings,
    get_settings,
)
from src.core.wiki import WIKI_PERMISSIONS
from tests.agents.sothoth.test_citation_checks import (
    FETCH_PODS,
    NODES,
    PODS,
    Support,
    _outcomes,
)
from tests.agents.sothoth.test_deep_research import _kept
from tests.agents.sothoth.test_sources import FILE_TOOLS, _call, _reader, _wrapped
from tests.agents.sothoth.test_unverified_notice import _no_results
from tests.agents.sothoth.test_write_page_note import _DownModel
from tests.conftest import DATABASE_URL, KeptUsage, ScriptedChatModel

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

CONFIG = {"configurable": {"thread_id": "t"}, "recursion_limit": 100}
RUNS = "What a pod runs"
FIRST = "Who wrote the first"
RUNS_TEXT = f"A pod runs one or more containers [{PODS}:2]."
FIRST_TEXT = f"Dr. Smith wrote the first one in 2015 [{PODS}:3]."
FLAG = f"> [!warning] The sources say a pod shares a network [{PODS}:4]."
VIDEO_PART = (
    '<iframe src="https://www.youtube-nocookie.com/embed/abc?start=0"></iframe>\n\n'
    f"> [0:00] A pod.\n> [0:04] It shares a network. [{PODS}:3-4]"
)
PLAN = _call(
    "plan_note",
    "call-plan",
    path="k8s/pods.md",
    title="Pods",
    sections=[
        {"heading": RUNS, "brief": "What a pod runs.", "evidence": [f"{PODS}:2"]},
        {
            "heading": FIRST,
            "brief": "Who wrote the first pod.",
            "evidence": [f"{PODS}:3-4"],
        },
    ],
)


def _write(heading: str, call_id: str) -> AIMessage:
    return _call("write_section", call_id, path="k8s/pods.md", heading=heading)


def _writers(*models: BaseChatModel) -> Callable[[], BaseChatModel]:
    """Makes each of models in turn, the last one again after that"""
    made: Iterator[BaseChatModel] = iter(models)
    last = models[-1]
    return lambda: next(made, last)


def _graph(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    model: ScriptedChatModel,
    writer: Callable[[], BaseChatModel],
    researcher: ScriptedChatModel | None = None,
    save: Callable[[], Awaitable[None]] | None = None,
) -> CompiledStateGraph:
    settings = get_settings()
    reader = _reader(sessions, run_id, wiki)
    tools = [fetch_source_tool(reader, 2000, 100)]

    return _wrapped(
        build_agent(
            load_agents(settings.agents, settings.models)["sothoth"],
            model=model,
            recursion_limit=load_agents(settings.agents, settings.models)[
                "sothoth"
            ].profile.recursion_limit,
            tools=[
                *tools,
                *note_tools(
                    reader,
                    wiki,
                    writer,
                    WikiSettings(max_section_chars=100, writer_note_chars=100),
                    3,
                ),
            ],
            middleware=[
                TagEvidenceMiddleware(reader, 3),
                HumanInTheLoopMiddleware(
                    {"write_research_plan": {"allowed_decisions": ["approve"]}},
                    interrupt_mode="per_call",
                ),
                DeepResearchMiddleware(DeepResearchSettings(), _kept),
            ],
            subagents=[
                researcher_subagent(
                    researcher or ScriptedChatModel(replies=[]),
                    tools,
                    [UnreadSearchResultsMiddleware(reader)],
                    ResearchLimitSettings(),
                    3,
                )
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
        gate=CompletionGateSettings(max_repairs=1),
        support=Support(),
        results=_no_results,
    )


def _results(state: dict[str, Any]) -> dict[str, ToolMessage]:
    """Each tool call's result, by its id"""
    return {
        message.tool_call_id: message
        for message in state["messages"]
        if isinstance(message, ToolMessage)
    }


async def test_a_plan_on_an_unread_source_or_lines_outside_one_is_refused_with_why(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "plan_note",
                "call-bad",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {
                        "heading": RUNS,
                        "brief": "What a pod runs.",
                        "evidence": [f"{PODS}:2", f"{NODES}:1", f"{PODS}:8-12"],
                    },
                    {"heading": RUNS, "brief": "Again.", "evidence": [f"{PODS}:4-3"]},
                ],
            ),
            PLAN,
            AIMessage(RUNS_TEXT),
        ]
    )
    graph = _graph(
        sessions, run_id, tmp_path, model, lambda: pytest.fail("no section is written")
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    refused = _results(state)["call-bad"]
    assert refused.status == "error"
    assert refused.text == (
        "The plan wasn't saved:\n"
        f"- Two sections are headed {RUNS!r}: give each its own.\n"
        f"- {NODES}:1: {NODES} isn't a snapshot this research read. Read it with "
        "fetch_source or reuse_source first.\n"
        f"- {PODS}:8-12: {PODS} has lines 1 to 9 only.\n"
        f"- {PODS}:4-3: the range ends before it starts."
    )
    assert _results(state)["call-plan"].status == "success"
    assert state["note_plans"] == {
        "k8s/pods.md": {
            "title": "Pods",
            "sections": PLAN.tool_calls[0]["args"]["sections"],
            "written": [],
        }
    }
    assert not (tmp_path / "k8s/pods.md").exists()


async def test_a_section_resting_on_too_many_characters_is_refused(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "plan_note",
                "call-big",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {"heading": RUNS, "brief": "All.", "evidence": [f"{PODS}:1-9"]}
                ],
            ),
            AIMessage(RUNS_TEXT),
        ]
    )
    graph = _graph(
        sessions, run_id, tmp_path, model, lambda: pytest.fail("no section is written")
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    assert _results(state)["call-big"].text.startswith(
        f"The plan wasn't saved:\n- Section {RUNS!r} rests on "
    )
    assert "more than the 100 one section may" in _results(state)["call-big"].text
    assert state["note_plans"] == {}


async def test_a_note_is_written_only_from_a_plan(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[FETCH_PODS, _write(RUNS, "call-section"), AIMessage(RUNS_TEXT)]
    )
    graph = _graph(
        sessions, run_id, tmp_path, model, lambda: pytest.fail("no section is written")
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    assert "write_file" not in model.offered_tools[0]
    assert {"edit_file", "plan_note", "write_section"} <= model.offered_tools[0]
    results = _results(state)
    assert results["call-section"].status == "error"
    assert results["call-section"].text == (
        "/wiki/k8s/pods.md has no plan in this research. Plan it with plan_note first."
    )
    assert not (tmp_path / "k8s/pods.md").exists()


async def test_an_edit_adding_a_citation_or_a_section_is_checked_with_the_page(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    def edit(call_id: str, old: str, new: str) -> AIMessage:
        return _call(
            "edit_file",
            call_id,
            file_path="/wiki/k8s/pods.md",
            old_string=old,
            new_string=new,
        )

    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "plan_note",
                "call-plan",
                path="k8s/pods.md",
                title="Pods",
                sections=[PLAN.tool_calls[0]["args"]["sections"][0]],
            ),
            _write(RUNS, "call-runs"),
            edit("call-section", "# Pods", f"# Pods\n\n## {FIRST}\n\n{FLAG}"),
            edit("call-cite", f"[{PODS}:2]", f"[{PODS}:40]"),
            AIMessage(RUNS_TEXT),
            edit("call-fix", f"[{PODS}:40]", f"[{PODS}:2]"),
            AIMessage(RUNS_TEXT),
        ]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)])

    async def save() -> None:
        pass

    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer, save=save)

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    results = _results(state)
    assert {results[call].status for call in ("call-section", "call-cite")} == {
        "success"
    }
    assert f"[{PODS}:40] names a line {PODS} doesn't have" in model.requests[6][-1].text
    assert _outcomes(state) == ["sent_back", "passed"]
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {FIRST}\n\n{FLAG}\n\n## {RUNS}\n\n{RUNS_TEXT}\n"
    )


async def test_sections_are_written_in_order_each_from_only_its_lines(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            PLAN,
            _write(FIRST, "call-early"),
            _write("Networking", "call-unplanned"),
            _write(RUNS, "call-runs"),
            _write(RUNS, "call-again"),
            _write(FIRST, "call-first"),
            AIMessage(f"{RUNS_TEXT}\n\n{FIRST_TEXT}"),
        ]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT), AIMessage(FIRST_TEXT)])
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer)

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    results = _results(state)
    assert f"the next is {RUNS!r}" in results["call-early"].text
    assert "'Networking' isn't a section of the plan of /wiki/k8s/pods.md" in (
        results["call-unplanned"].text
    )
    assert f"{RUNS!r} is written. Change its sentences with edit_file." in (
        results["call-again"].text
    )
    assert results["call-runs"].text.startswith(
        f"Added {RUNS!r}, section 1 of 2, to /wiki/k8s/pods.md. Next: {FIRST!r}.\n"
        f"<write_section untrusted>\n{RUNS_TEXT}\n</write_section>"
    )
    first, second = (request[0].text for request in writer.requests)
    assert "such as $x^2$, with no space just inside either `$`" in first
    assert "write no `$$` block" in first
    assert f"[{PODS}:2] A pod runs one or more containers." in first
    assert f"[{PODS}:3]" not in first
    assert f"[{PODS}:3] Dr. Smith wrote the first one in 2015!" in second
    assert f"[{PODS}:4] It shares a network." in second
    assert f"[{PODS}:2] A pod runs" not in second
    assert f"## {RUNS}\n\n{RUNS_TEXT}" in second
    page = f"# Pods\n\n## {RUNS}\n\n{RUNS_TEXT}\n\n## {FIRST}\n\n{FIRST_TEXT}\n"
    assert (tmp_path / "k8s/pods.md").read_text() == page
    assert state["note_plans"]["k8s/pods.md"]["written"] == [RUNS, FIRST]
    assert _outcomes(state) == ["passed"]


async def test_a_plan_replaces_the_sections_a_page_has_and_adds_the_others_after_it(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/pods.md").write_text(
        f"# Pods\n\nMy own line.\n\n## {RUNS}\n\nOld text.\n\n## Mine\n\nKept.\n"
    )
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "plan_note",
                "call-plan",
                **{**PLAN.tool_calls[0]["args"], "title": "Ignored"},
            ),
            _write(RUNS, "call-runs"),
            _write(FIRST, "call-first"),
            AIMessage(f"{RUNS_TEXT}\n\n{FIRST_TEXT}"),
        ]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT), AIMessage(FIRST_TEXT)])
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer)

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    assert (
        "The page exists: a section whose heading it has replaces that section, and "
        "the others go after what it holds." in _results(state)["call-plan"].text
    )
    assert "My own line." in writer.requests[0][0].text
    assert "Old text." not in writer.requests[0][0].text
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\nMy own line.\n\n## {RUNS}\n\n{RUNS_TEXT}\n\n## Mine\n\nKept.\n"
        f"\n## {FIRST}\n\n{FIRST_TEXT}\n"
    )


async def test_planning_a_page_again_rewrites_its_sections_in_place(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    again = f"A pod runs its containers [{PODS}:2]."
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            PLAN,
            _write(RUNS, "call-runs"),
            _write(FIRST, "call-first"),
            _call("plan_note", "call-again", **PLAN.tool_calls[0]["args"]),
            _write(RUNS, "call-runs-again"),
            AIMessage(f"{again}\n\n{FIRST_TEXT}"),
        ]
    )
    writer = ScriptedChatModel(
        replies=[AIMessage(RUNS_TEXT), AIMessage(FIRST_TEXT), AIMessage(again)]
    )
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer)

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    assert _results(state)["call-runs-again"].status == "success"
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {RUNS}\n\n{again}\n\n## {FIRST}\n\n{FIRST_TEXT}\n"
    )
    assert state["note_plans"]["k8s/pods.md"]["written"] == [RUNS]


class _EditedMeanwhile(ScriptedChatModel):
    page: Path

    @override
    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.page.write_text(
            self.page.read_text().replace("My own line.", "My edited line.")
        )
        return self._generate(messages, stop, run_manager, **kwargs)


async def test_an_edit_made_while_a_section_is_written_is_kept(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    page = tmp_path / "k8s/pods.md"
    page.parent.mkdir()
    page.write_text("# Pods\n\nMy own line.\n")
    model = ScriptedChatModel(
        replies=[FETCH_PODS, PLAN, _write(RUNS, "call-runs"), AIMessage(RUNS_TEXT)]
    )
    graph = _graph(
        sessions,
        run_id,
        tmp_path,
        model,
        lambda: _EditedMeanwhile(replies=[AIMessage(RUNS_TEXT)], page=page),
    )

    await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    assert page.read_text() == (
        f"# Pods\n\nMy edited line.\n\n## {RUNS}\n\n{RUNS_TEXT}\n"
    )


async def test_a_writer_failure_is_told_to_the_agent_and_the_section_retried(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            PLAN,
            _write(RUNS, "call-down"),
            _write(RUNS, "call-outside"),
            _write(RUNS, "call-runs"),
            AIMessage(RUNS_TEXT),
        ]
    )
    graph = _graph(
        sessions,
        run_id,
        tmp_path,
        model,
        _writers(
            _DownModel(replies=[]),
            ScriptedChatModel(replies=[AIMessage(f"It shares a network [{PODS}:4].")]),
            ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)]),
        ),
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    results = _results(state)
    assert results["call-down"].status == "error"
    assert f"The writer failed to write {RUNS!r}, so nothing was added. Call " in (
        results["call-down"].text
    )
    assert results["call-outside"].status == "error"
    assert results["call-outside"].text == (
        f"The writer's text for {RUNS!r} wasn't added:\n"
        f"- [{PODS}:4] names lines outside the plan of {RUNS!r}.\n"
        "Call write_section again to retry."
    )
    assert results["call-runs"].status == "success"
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {RUNS}\n\n{RUNS_TEXT}\n"
    )


async def test_a_section_with_a_claim_citing_no_planned_lines_is_refused(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    wide = "How it is told"
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "plan_note",
                "call-plan",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {
                        "heading": RUNS,
                        "brief": "What it runs.",
                        "evidence": [f"{PODS}:2"],
                    },
                    {
                        "heading": wide,
                        "brief": "Its lines.",
                        "evidence": [f"{PODS}:3-6"],
                    },
                ],
            ),
            _write(RUNS, "call-uncited"),
            _write(RUNS, "call-reversed"),
            _write(RUNS, "call-runs"),
            _write(wide, "call-wide"),
            AIMessage(RUNS_TEXT),
        ]
    )
    code = "```yaml\nkind: Pod\n```"
    graph = _graph(
        sessions,
        run_id,
        tmp_path,
        model,
        _writers(
            ScriptedChatModel(
                replies=[
                    AIMessage(
                        f"{RUNS_TEXT} It is small. It runs [{PODS}: 2] containers."
                    )
                ]
            ),
            ScriptedChatModel(
                replies=[AIMessage(f"A pod runs containers [{PODS}:2-1].")]
            ),
            ScriptedChatModel(replies=[AIMessage(f"{RUNS_TEXT}\n\n{code}")]),
            ScriptedChatModel(
                replies=[AIMessage(f"It is told in four lines [{PODS}:3-6].")]
            ),
        ),
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    results = _results(state)
    assert results["call-uncited"].text == (
        f"The writer's text for {RUNS!r} wasn't added:\n"
        "- 'It is small.' cites no line.\n"
        f"- 'It runs [{PODS}: 2] containers.' cites no line.\n"
        f"- [{PODS}: 2] isn't written as [src_<id>:<line>] or "
        "[src_<id>:<first>-<last>].\n"
        "Call write_section again to retry."
    )
    assert results["call-reversed"].text == (
        f"The writer's text for {RUNS!r} wasn't added:\n"
        f"- [{PODS}:2-1] names no line: lines count from 1, and a range ends after "
        "it starts.\n"
        "Call write_section again to retry."
    )
    assert results["call-runs"].status == "success"
    assert results["call-wide"].text == (
        f"The writer's text for {wide!r} wasn't added:\n"
        f"- [{PODS}:3-6] names 4 lines, more than 3.\n"
        "Call write_section again to retry."
    )
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {RUNS}\n\n{RUNS_TEXT}\n\n{code}\n"
    )


async def test_a_section_the_writer_keeps_failing_waits_for_a_new_plan(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            PLAN,
            _write(RUNS, "call-1"),
            _write(RUNS, "call-2"),
            _write(RUNS, "call-3"),
            _write(RUNS, "call-4"),
            _call("plan_note", "call-again", **PLAN.tool_calls[0]["args"]),
            _write(RUNS, "call-5"),
            AIMessage(RUNS_TEXT),
        ]
    )
    down = _DownModel(replies=[])
    graph = _graph(
        sessions,
        run_id,
        tmp_path,
        model,
        _writers(down, down, down, ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)])),
    )

    state = await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    results = _results(state)
    assert results["call-4"].text == (
        f"The writer failed {RUNS!r} 3 times, the most one section may. Plan the "
        "page again with this section on other lines or another brief, or without it."
    )
    assert results["call-5"].status == "success"


async def test_the_writer_gets_only_the_end_of_a_long_page(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/pods.md").write_text(f"# Pods\n\n{'x' * 150}\n\nLast line.\n")
    model = ScriptedChatModel(
        replies=[FETCH_PODS, PLAN, _write(RUNS, "call-runs"), AIMessage(RUNS_TEXT)]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)])
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer)

    await graph.ainvoke({"messages": [HumanMessage("Note pods.")]}, CONFIG)

    asked = writer.requests[0][0].text
    assert f"<note untrusted>\n{'x' * 87}\n\nLast line.\n\n</note>" in asked


async def test_deep_research_writes_its_report_into_its_note_from_a_plan(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_research_plan",
                "call-research",
                sub_questions=["What does a pod run?"],
                note="k8s/pods.md",
            ),
            _call(
                "task",
                "call-research",
                description="What does a pod run?",
                subagent_type="researcher",
            ),
            _call(
                "plan_note",
                "call-plan",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {
                        "heading": RUNS,
                        "brief": "What it runs.",
                        "evidence": [f"{PODS}:2"],
                    }
                ],
            ),
            _write(RUNS, "call-runs"),
            AIMessage(RUNS_TEXT),
        ]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)])
    researcher = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "Findings",
                "call-findings",
                findings=[
                    {"finding": "A pod runs containers.", "evidence": [f"{PODS}:2"]}
                ],
            ),
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer, researcher)

    await graph.ainvoke(
        {"messages": [HumanMessage("What does a pod run?")], "deep_research": True},
        CONFIG,
    )
    state = await graph.ainvoke(Command(resume={"type": "approve"}), CONFIG)

    assert "call `plan_note` with the path k8s/pods.md" in model.requests[1][0].text
    assert _results(state)["call-runs"].status == "success"
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {RUNS}\n\n{RUNS_TEXT}\n"
    )
    assert _outcomes(state) == ["passed"]
    assert without_source_list(state["messages"][-1].text) == RUNS_TEXT


async def test_a_callout_citing_lines_no_researcher_returned_is_sent_back(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    flag = _call(
        "edit_file",
        "call-flag",
        file_path="/wiki/k8s/pods.md",
        old_string="# Pods",
        new_string=f"# Pods\n\n{FLAG}",
    )
    unflag = _call(
        "edit_file",
        "call-unflag",
        file_path="/wiki/k8s/pods.md",
        old_string=f"\n\n{FLAG}",
        new_string="",
    )
    model = ScriptedChatModel(
        replies=[
            _call(
                "write_research_plan",
                "call-research",
                sub_questions=["What does a pod run?"],
                note="k8s/pods.md",
            ),
            _call(
                "task",
                "call-research",
                description="What does a pod run?",
                subagent_type="researcher",
            ),
            _call(
                "plan_note",
                "call-plan",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {
                        "heading": RUNS,
                        "brief": "What it runs.",
                        "evidence": [f"{PODS}:2"],
                    }
                ],
            ),
            _write(RUNS, "call-runs"),
            flag,
            AIMessage(RUNS_TEXT),
            unflag,
            AIMessage(RUNS_TEXT),
        ]
    )
    writer = ScriptedChatModel(replies=[AIMessage(RUNS_TEXT)])
    researcher = ScriptedChatModel(
        replies=[
            FETCH_PODS,
            _call(
                "Findings",
                "call-findings",
                findings=[
                    {"finding": "A pod runs containers.", "evidence": [f"{PODS}:2"]}
                ],
            ),
        ]
    )

    async def save() -> None:
        pass

    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer, researcher, save)

    await graph.ainvoke(
        {"messages": [HumanMessage("What does a pod run?")], "deep_research": True},
        CONFIG,
    )
    state = await graph.ainvoke(Command(resume={"type": "approve"}), CONFIG)

    assert (
        f"[{PODS}:4] names lines no researcher returned: a > [!warning] callout cites "
        "only lines the researchers' findings give"
    ) in model.requests[6][-1].text
    assert _outcomes(state) == ["sent_back", "passed"]
    assert (tmp_path / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## {RUNS}\n\n{RUNS_TEXT}\n"
    )


async def test_the_writers_tokens_count_toward_the_research_calls_spend(
    sessions: async_sessionmaker[AsyncSession], run_id: UUID, tmp_path: Path
):
    usage = KeptUsage(get_settings().spend)
    model = ScriptedChatModel(
        replies=[FETCH_PODS, PLAN, _write(RUNS, "call-runs"), AIMessage(RUNS_TEXT)]
    )
    writer = ScriptedChatModel(
        replies=[
            AIMessage(
                RUNS_TEXT,
                usage_metadata={
                    "input_tokens": 400,
                    "output_tokens": 20,
                    "total_tokens": 420,
                },
            )
        ]
    )
    graph = _graph(sessions, run_id, tmp_path, model, lambda: writer)

    await graph.ainvoke(
        {"messages": [HumanMessage("Note pods.")]}, {**CONFIG, "callbacks": [usage]}
    )

    assert [
        (call["model"], call["inputTokens"], call["outputTokens"])
        for call in usage.agent_usage()
    ] == [("gpt-6-luna", 400, 20)]
