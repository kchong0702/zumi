import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from ag_ui.core import RunAgentInput
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.enums import Mode
from src.agents.sothoth.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.sources_middleware import (
    CitedReadsMiddleware,
    SourcesMiddleware,
)
from src.agents.sothoth.tools import fetch_source_tool
from src.agents.zumi.async_tasks import AsyncTasksMiddleware, CancelRun
from src.agents.zumi.research_mode_middleware import ResearchModeMiddleware
from src.agents.zumi.tools import research_agent_tool
from src.app.agui import events
from src.core.config import (
    CompletionGateSettings,
    DeepResearchSettings,
    SourcesSettings,
    get_settings,
)
from src.features.runs.enums import RunStatus
from src.features.runs.repository import create_run
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import get_or_create_thread
from src.infrastructure.sources import SourceReader
from src.infrastructure.sources.lines import source_id, text_sha256
from tests.agents.sothoth.test_completion_gate import Support
from tests.agents.sothoth.test_sources import _call, _ledger
from tests.agents.sothoth.test_unverified_notice import _no_record, _no_results
from tests.agents.zumi.test_research_mode_middleware import _zumi
from tests.agents.zumi.test_zumi import HandingOverChatModel
from tests.conftest import DATABASE_URL, ScriptedChatModel, event_stream_on
from tests.infrastructure.sources.conftest import FakeSandbox, started
from tests.infrastructure.sources.test_reader import BLOCKS, Uploads

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SLIDES = b"%PDF-1.4 lecture slides"
ASSET = f"asset:{hashlib.sha256(SLIDES).hexdigest()}"
SLIDES_ID = source_id(
    text_sha256(
        "Attention is all you need.\nIt says so.\n$$\\mathrm{softmax}(QK^T)V$$\n"
        "Model | BLEU\nBig | 28.4"
    )
)
ANSWER = f"The slides say attention is all you need [{SLIDES_ID}:1]."


def _sothoth(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    model: ScriptedChatModel,
    uploads: Uploads,
    support: Support,
) -> CompiledStateGraph:
    reader = SourceReader(
        sessions,
        run_id,
        SourcesSettings(),
        httpx.MockTransport(lambda request: pytest.fail("no link is fetched")),
        lambda video, languages: pytest.fail("no video is read"),
        started(FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})),
        None,
        uploads,
        wiki,
        None,
    )
    settings = get_settings()
    return build_agent(
        load_agents(settings.agents)["sothoth"],
        model=model,
        recursion_limit=settings.recursion_limit,
        tools=[fetch_source_tool(reader, 2000, 100)],
        middleware=[
            CitedReadsMiddleware(reader),
            SourcesMiddleware(reader),
            CompletionGateMiddleware(
                reader,
                support,
                _no_record,
                _no_results,
                CompletionGateSettings(max_repairs=1),
                None,
            ),
        ],
        wiki=wiki,
        checkpointer=InMemorySaver(),
    )


async def _ask(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki: Path,
    prompts: list[str],
    replies: list[AIMessage],
    uploads: Uploads,
) -> tuple[dict[str, Any], Support]:
    support = Support()
    graph = _sothoth(
        sessions, run_id, wiki, ScriptedChatModel(replies=replies), uploads, support
    )
    state: dict[str, Any] = {}
    for prompt in prompts:
        state = await graph.ainvoke(
            {"messages": [HumanMessage(prompt)]}, {"configurable": {"thread_id": "t"}}
        )
    return state, support


async def test_a_pdf_the_user_uploaded_is_cited_and_its_read_marked_theirs(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    state, support = await _ask(
        sessions,
        run_id,
        tmp_path,
        [f"What do my slides say? {ASSET}"],
        [_call("fetch_source", "call-1", url=ASSET), AIMessage(ANSWER)],
        Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)}),
    )

    assert state["messages"][-1].text == ANSWER
    assert [round_["outcome"] for round_ in state["completion_gate"]] == ["passed"]
    assert support.asked == [(ANSWER, [f"[{SLIDES_ID}:1] Attention is all you need."])]
    assert [row[:4] for row in _ledger(database)] == [("pdf", ASSET, SLIDES_ID, True)]


async def test_an_upload_from_an_earlier_message_of_the_thread_is_read_again(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    later = f"Slide 5 says attention is all you need [{SLIDES_ID}:1]."

    state, _ = await _ask(
        sessions,
        run_id,
        tmp_path,
        [f"What do my slides say? {ASSET}", "What does slide 5 say?"],
        [
            _call("fetch_source", "call-1", url=ASSET),
            AIMessage(ANSWER),
            _call("fetch_source", "call-2", url=ASSET),
            AIMessage(later),
        ],
        Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)}),
    )

    assert state["messages"][-1].text == later
    assert [row[:4] for row in _ledger(database)] == [("pdf", ASSET, SLIDES_ID, True)]


async def test_a_research_mode_turn_reads_an_upload_from_an_earlier_turn_of_zumis_thread(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    later = f"Slide 5 says attention is all you need [{SLIDES_ID}:1]."
    model = ScriptedChatModel(
        replies=[
            _call("fetch_source", "call-1", url=ASSET),
            AIMessage(ANSWER),
            _call("fetch_source", "call-2", url=ASSET),
            AIMessage(later),
        ]
    )
    uploads = Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)})

    @asynccontextmanager
    async def open_research_agent() -> AsyncIterator[CompiledStateGraph]:
        yield _sothoth(sessions, run_id, tmp_path, model, uploads, Support())

    zumi = _zumi(open_research_agent)
    for prompt in [f"What do my slides say? {ASSET}", "What does slide 5 say?"]:
        state = await zumi.ainvoke(
            {"messages": [HumanMessage(prompt)], "mode": Mode.research},
            {"configurable": {"thread_id": "zumi"}},
        )

    assert state["messages"][-1].text == later
    assert [row[:4] for row in _ledger(database)] == [("pdf", ASSET, SLIDES_ID, True)]


async def test_a_deep_research_task_reads_an_upload_from_an_earlier_turn_of_zumis_thread(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
):
    later = f"Slide 5 says attention is all you need [{SLIDES_ID}:1]."
    model = ScriptedChatModel(
        replies=[
            _call("fetch_source", "call-1", url=ASSET),
            AIMessage(ANSWER),
            _call("fetch_source", "call-2", url=ASSET),
            AIMessage(later),
        ]
    )
    uploads = Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)})
    started: list[RunAgentInput] = []

    async def start_run(
        agent: str, thread: UUID, user_id: UUID, turn: RunAgentInput, text: str | None
    ) -> None:
        """Queues the task's run as the runner does, keeping its turn"""
        await create_run(
            sessions,
            event_stream_on(sessions),
            thread,
            "harness",
            turn,
            text,
            RunStatus.pending,
            agent,
            events.run_started(agent, turn),
        )
        started.append(turn)

    @asynccontextmanager
    async def open_research_agent() -> AsyncIterator[CompiledStateGraph]:
        yield _sothoth(sessions, run_id, tmp_path, model, uploads, Support())

    parent = await get_or_create_thread(sessions, uuid4(), ThreadKind.general, None)
    tasks = AsyncTasksMiddleware(
        sessions, start_run, cast(CancelRun, None), DeepResearchSettings()
    )
    zumi = create_agent(
        HandingOverChatModel(replies=[]),
        [research_agent_tool(open_research_agent)],
        middleware=[
            ResearchModeMiddleware(open_research_agent, sessions, start_run),
            tasks,
        ],
        checkpointer=InMemorySaver(),
    )
    for prompt, mode in [
        (f"What do my slides say? {ASSET}", Mode.research),
        ("What does slide 5 say?", Mode.deep_research),
    ]:
        await zumi.ainvoke(
            {"messages": [HumanMessage(prompt)], "mode": mode},
            {
                "configurable": {"thread_id": str(parent.id)},
                "metadata": {"run_id": str(uuid4())},
            },
        )
    [task] = started
    state = await _sothoth(
        sessions, run_id, tmp_path, model, uploads, Support()
    ).ainvoke(
        {
            **(task.forwarded_props or {}),
            "messages": [HumanMessage(message.content) for message in task.messages],
        },
        {"configurable": {"thread_id": task.thread_id}},
    )

    assert state["messages"][-1].text == later
    assert [row[:4] for row in _ledger(database)] == [("pdf", ASSET, SLIDES_ID, True)]


@pytest.mark.parametrize(
    ("prompt", "uploads", "refusal"),
    [
        (
            "What do my slides say?",
            Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)}),
            f"{ASSET} isn't a file the user gave in this conversation, so it can't be read",
        ),
        (
            f"What do my slides say? {ASSET}",
            Uploads({}),
            f"{ASSET} isn't a file this user uploaded",
        ),
        (
            f"What does my photo show? {ASSET}",
            Uploads({ASSET.removeprefix("asset:"): ("image/png", SLIDES)}),
            f"{ASSET} is image/png, which can't be read",
        ),
    ],
)
async def test_an_upload_that_cannot_be_read_reaches_the_model_as_an_error(
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    database: Engine,
    tmp_path: Path,
    prompt: str,
    uploads: Uploads,
    refusal: str,
):
    state, _ = await _ask(
        sessions,
        run_id,
        tmp_path,
        [prompt],
        [
            _call("fetch_source", "call-1", url=ASSET),
            AIMessage("The file could not be read."),
        ],
        uploads,
    )

    [read] = [m for m in state["messages"] if isinstance(m, ToolMessage)]
    assert read.status == "error"
    assert read.text.startswith(refusal)
    assert _ledger(database) == []
