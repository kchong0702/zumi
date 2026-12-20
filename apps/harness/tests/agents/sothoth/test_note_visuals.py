from pathlib import Path
from uuid import UUID

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Engine

from src.app.container import sothoth as sothoth_container
from src.clients.zumi_api import RunTokenAuth
from src.core.config import BrowserServer, WikiSettings
from src.infrastructure.sources.lines import source_id, text_sha256
from tests.agents.sothoth.test_wiki import (
    WikiApi,
    _call,
    _landed,
    _open,
    _zumi_api,
    browser,
    wiki_api,
    wiki_repo,
)
from tests.conftest import DATABASE_URL, USER, ScriptedChatModel
from tests.infrastructure.sources.test_images import SOURCE, SVG, SVG_ID, _libraries
from tests.infrastructure.sources.test_visuals import (
    CAPTIONS,
    EMBED,
    OEMBED,
    VIDEO,
    _captions,
)

__all__ = ["browser", "wiki_api", "wiki_repo"]

SNAPSHOT = source_id(text_sha256("\n".join(CAPTIONS)))
"""The id of the snapshot of VIDEO's captions"""

SECTION = f"A pod is the smallest unit [{SNAPSHOT}:1]."
"""The note's one section, as the writer writes it"""

VISUALS = (
    f'<iframe src="{EMBED}{VIDEO}?start=0&end=9"></iframe>\n\n'
    f"> {CAPTIONS[0]}\n> [0:04] It runs exactly one container. [{SNAPSHOT}:1-2]\n\n"
    f"![[{SVG_ID}.svg]]\n{SOURCE}"
)
"""A video part that quotes a line the video doesn't say, and an image"""


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Serves YouTube's captions and oEmbed and the image libraries to the research
    agent, and lists the addresses it asked for"""
    asked: list[str] = []
    libraries = _libraries(asked)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oembed":
            asked.append(str(request.url))
            return httpx.Response(200, content=OEMBED)
        return libraries.handle_request(request)

    monkeypatch.setattr(
        sothoth_container, "PublicTransport", lambda: httpx.MockTransport(answer)
    )
    monkeypatch.setattr(sothoth_container, "youtube_transcript", _captions)
    return asked


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_a_note_lands_with_a_checked_video_part_and_a_sourced_image(
    database: Engine,
    run_id: UUID,
    wiki_api: WikiApi,
    browser: BrowserServer,
    web: list[str],
    tmp_path: Path,
):
    answer = SECTION
    model = ScriptedChatModel(
        replies=[
            _call("read_file", "call-1", file_path="/write-notes/SKILL.md"),
            _call(
                "fetch_source",
                "call-2",
                url=f"https://www.youtube.com/watch?v={VIDEO}",
            ),
            _call("find_images", "call-3", query="TCP handshake"),
            _call(
                "save_image",
                "call-4",
                library="commons",
                image="File:Tcp-handshake.svg",
            ),
            _call(
                "plan_note",
                "call-5",
                path="k8s/pods.md",
                title="Pods",
                sections=[
                    {
                        "heading": "What a pod is",
                        "brief": "What a pod is.",
                        "evidence": [f"{SNAPSHOT}:1"],
                    }
                ],
            ),
            _call(
                "write_section", "call-6", path="k8s/pods.md", heading="What a pod is"
            ),
            _call(
                "edit_file",
                "call-7",
                file_path="/wiki/k8s/pods.md",
                old_string=SECTION,
                new_string=f"{SECTION}\n\n{VISUALS}",
            ),
            AIMessage(answer),
            _call(
                "edit_file",
                "call-8",
                file_path="/wiki/k8s/pods.md",
                old_string="It runs exactly one container.",
                new_string="It runs one or more containers.",
            ),
            AIMessage(answer),
        ]
    )

    async with _open(
        RunTokenAuth(_zumi_api(), run_id, UUID(USER), registered=True),
        model,
        browser,
        WikiSettings(dir=tmp_path / "runs"),
        run_id=run_id,
        writer=lambda: ScriptedChatModel(replies=[AIMessage(SECTION)]),
    ) as graph:
        result = await graph.ainvoke(
            {"messages": [HumanMessage("Note what a pod is.")]},
            {"configurable": {"thread_id": "t"}},
        )
    sent_back = model.requests[8][-1]
    assert isinstance(sent_back, HumanMessage)
    assert (
        f"k8s/pods.md: its video part of {VIDEO} quotes lines that aren't lines of "
        f"{SNAPSHOT} as written, in order, from line 1 to line 2"
    ) in sent_back.text
    assert "find_images untrusted" in str(model.requests[3][-1].content)
    assert result["messages"][-1].text.startswith(f"{answer}\n\nSources, as fetched:")
    landed = _landed(wiki_api.access, tmp_path)
    assert (landed / "k8s/pods.md").read_text() == (
        f"# Pods\n\n## What a pod is\n\n{SECTION}\n\n{VISUALS}\n".replace(
            "It runs exactly one container.", "It runs one or more containers."
        )
    )
    assert (landed / "media" / f"{SVG_ID}.svg").read_bytes() == SVG
    assert (landed / "sources" / f"{SNAPSHOT}.md").exists()
    assert [url for url in web if "/oembed" in url] == [
        (
            "https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch"
            f"%3Fv%3D{VIDEO}&format=json"
        )
    ]


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_an_image_library_failing_unexpectedly_gives_the_model_only_its_type(
    database: Engine,
    run_id: UUID,
    wiki_api: WikiApi,
    browser: BrowserServer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"secret detail of {request.url}")

    monkeypatch.setattr(
        sothoth_container, "PublicTransport", lambda: httpx.MockTransport(broken)
    )
    model = ScriptedChatModel(
        replies=[
            _call("read_file", "call-1", file_path="/write-notes/SKILL.md"),
            _call("find_images", "call-2", query="TCP handshake"),
            _call(
                "save_image",
                "call-3",
                library="commons",
                image="File:Tcp-handshake.svg",
            ),
            AIMessage("No image could be found."),
        ]
    )

    async with _open(
        RunTokenAuth(_zumi_api(), run_id, UUID(USER), registered=True),
        model,
        browser,
        WikiSettings(dir=tmp_path / "runs"),
        run_id=run_id,
    ) as graph:
        result = await graph.ainvoke(
            {"messages": [HumanMessage("Note what a TCP handshake is.")]},
            {"configurable": {"thread_id": "t"}},
        )

    assert [model.requests[at][-1].text for at in (2, 3)] == [
        "find_images failed: RuntimeError",
        "save_image failed: RuntimeError",
    ]
    assert result["messages"][-1].text == "No image could be found."
