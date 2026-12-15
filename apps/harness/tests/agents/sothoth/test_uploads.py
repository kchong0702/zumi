import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from src.agents import build_agent, load_agents
from src.agents.sothoth.completion_gate import CompletionGateMiddleware
from src.agents.sothoth.sources_middleware import (
    SourcesMiddleware,
    UncitedReadsMiddleware,
)
from src.agents.sothoth.tools import fetch_source_tool
from src.core.config import CompletionGateSettings, SourcesSettings, get_settings
from src.infrastructure.sources import SourceReader
from src.infrastructure.sources.lines import source_id, text_sha256
from tests.agents.sothoth.test_completion_gate import Support
from tests.agents.sothoth.test_sources import _call, _ledger
from tests.conftest import DATABASE_URL, ScriptedChatModel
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


async def _ask(
    engine: AsyncEngine,
    run_id: str,
    wiki: Path,
    prompt: str,
    replies: list[AIMessage],
    uploads: Uploads,
) -> tuple[dict[str, Any], Support]:
    settings = get_settings()
    reader = SourceReader(
        engine,
        run_id,
        SourcesSettings(),
        httpx.MockTransport(lambda request: pytest.fail("no link is fetched")),
        lambda video, languages: pytest.fail("no video is read"),
        started(FakeSandbox({"blocks.json": json.dumps(BLOCKS).encode()})),
        None,
        uploads,
        wiki,
    )
    support = Support()
    state = await build_agent(
        load_agents(settings.agents)["sothoth"],
        model=ScriptedChatModel(replies=replies),
        recursion_limit=settings.recursion_limit,
        tools=[fetch_source_tool(reader, 2000)],
        middleware=[
            UncitedReadsMiddleware(reader),
            SourcesMiddleware(reader),
            CompletionGateMiddleware(
                reader, support, CompletionGateSettings(max_repairs=1)
            ),
        ],
        wiki=wiki,
        checkpointer=InMemorySaver(),
    ).ainvoke(
        {"messages": [HumanMessage(prompt)]}, {"configurable": {"thread_id": "t"}}
    )
    return state, support


async def test_a_pdf_the_user_uploaded_is_cited_and_its_read_marked_theirs(
    engine: AsyncEngine, run_id: str, database: Engine, tmp_path: Path
):
    state, support = await _ask(
        engine,
        run_id,
        tmp_path,
        f"What do my slides say? {ASSET}",
        [_call("fetch_source", "call-1", url=ASSET), AIMessage(ANSWER)],
        Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)}),
    )

    assert state["messages"][-1].text == ANSWER
    assert [round_["outcome"] for round_ in state["completion_gate"]] == ["passed"]
    assert support.asked == [(ANSWER, [f"[{SLIDES_ID}:1] Attention is all you need."])]
    assert _ledger(database) == [("pdf", ASSET, SLIDES_ID, True, True)]


@pytest.mark.parametrize(
    ("prompt", "uploads", "refusal"),
    [
        (
            "What do my slides say?",
            Uploads({ASSET.removeprefix("asset:"): ("application/pdf", SLIDES)}),
            f"{ASSET} isn't a file the user gave in this message, so it can't be read",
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
    engine: AsyncEngine,
    run_id: str,
    database: Engine,
    tmp_path: Path,
    prompt: str,
    uploads: Uploads,
    refusal: str,
):
    state, _ = await _ask(
        engine,
        run_id,
        tmp_path,
        prompt,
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
