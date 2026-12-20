import base64
import os
import re
import subprocess
from collections.abc import Callable
from datetime import UTC
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from deepagents.backends import FilesystemBackend
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth import graph as graph_module
from src.agents.sothoth.middlewares import wiki_first_middleware
from src.agents.sothoth.middlewares.wiki_first_middleware import WikiFirstMiddleware
from src.agents.sothoth.middlewares.wiki_middleware import UntrustedWikiMiddleware
from src.clients.zumi_api import RunTokenAuth, WikiAccess
from src.core.config import BrowserServer, WikiSettings, get_settings
from src.core.wiki import WIKI_PERMISSIONS
from src.infrastructure.sources.lines import source_id, text_sha256
from src.infrastructure.wiki import (
    fetch_media,
    open_checkout,
    save_checkout,
    user_lines,
)
from tests.agents.sothoth import test_wiki
from tests.agents.sothoth.test_sources import _reader
from tests.agents.sothoth.test_wiki import (
    PODS,
    WikiApi,
    _call,
    _git,
    _landed,
    _no_redo,
    _open,
    _seed,
    _zumi_api,
)
from tests.conftest import DATABASE_URL, USER, ScriptedChatModel
from tests.infrastructure.sources.test_reader import ARTICLE_LINES
from tests.infrastructure.sources.test_reuse import _run_of

wiki_repo = test_wiki.wiki_repo
wiki_api = test_wiki.wiki_api
browser = test_wiki.browser
web = test_wiki.web

PODS_ID = source_id(text_sha256("\n".join(ARTICLE_LINES)))
NOTE = "Pods share no network."
CONTAINERS = f"A pod runs one or more containers [{PODS_ID}:2]."


def _push_as_user(
    access: WikiAccess, tmp_path: Path, edit: Callable[[Path], object]
) -> None:
    """Pushes edit of a fresh clone of the wiki as the user, the way Obsidian's git
    plugin pushes under their own name"""
    clone = tmp_path / f"user-{uuid4().hex[:8]}"
    basic = base64.b64encode(f"{access.access_token}:".encode()).decode()
    git = ["git", "-c", f"http.extraHeader=Authorization: Basic {basic}"]
    subprocess.run(
        [*git, "clone", "--quiet", access.repo_url, str(clone)],
        check=True,
        env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"},
    )
    edit(clone)
    for args in (
        ["add", "--all"],
        [
            "-c",
            "user.name=Kelvin",
            "-c",
            "user.email=kelvin@zumi.invalid",
            "commit",
            "-qm",
            "my note",
        ],
        ["push", "--quiet", "origin", "HEAD:main"],
    ):
        subprocess.run([*git, "-C", str(clone), *args], check=True)


def _add_line(after: str, line: str) -> Callable[[Path], object]:
    def edit(clone: Path) -> object:
        page = clone / "k8s/pods.md"
        return page.write_text(
            page.read_text().replace(f"{after}\n", f"{after}\n{line}\n")
        )

    return edit


@pytest.fixture
def no_web(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses the research agent asks the web for, each refused"""
    asked: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(503)

    monkeypatch.setattr(
        graph_module, "PublicTransport", lambda: httpx.MockTransport(refuse)
    )
    return asked


@pytest.mark.parametrize("wiki_repo", ["bare repo"], indirect=True)
async def test_read_file_lists_the_users_lines_and_marks_the_uncited_ones_from_you(
    wiki_repo: WikiAccess, tmp_path: Path
):
    settings = get_settings()
    wiki = WikiSettings(dir=tmp_path / "runs")
    await _seed(wiki_repo, wiki)
    _push_as_user(
        wiki_repo,
        tmp_path,
        _add_line(
            "A pod runs containers.",
            f"{NOTE}\nPods are cheap [src_000000000000:1].",
        ),
    )

    async def access() -> WikiAccess:
        return wiki_repo

    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "read_file", "args": {"file_path": path}, "id": path}
                    for path in (
                        "/wiki/k8s/pods.md",
                        "/wiki/k8s/nodes.md",
                        "/find-sources/SKILL.md",
                    )
                ],
            ),
            AIMessage("Done."),
        ]
    )
    async with open_checkout(wiki, access) as checkout:
        (checkout.path / "k8s/nodes.md").write_text(f"{NOTE}\n")
        await build_agent(
            load_agents(settings.agents, settings.models)["sothoth"],
            model=model,
            recursion_limit=load_agents(settings.agents, settings.models)[
                "sothoth"
            ].profile.recursion_limit,
            middleware=[
                WikiFirstMiddleware(partial(user_lines, wiki, checkout.path)),
                UntrustedWikiMiddleware(partial(fetch_media, checkout, wiki, access)),
            ],
            routes={
                "/wiki/": FilesystemBackend(root_dir=checkout.path, virtual_mode=True)
            },
            permissions=WIKI_PERMISSIONS,
        ).ainvoke({"messages": [HumanMessage("What is a pod?")]})

    read = {
        m.tool_call_id: m.text for m in model.requests[1] if isinstance(m, ToolMessage)
    }
    assert read["/wiki/k8s/pods.md"].endswith(
        "</read_file>\n\nLines the user wrote: 4-5. Only add new blocks to this page.\n"
        "From you, the user's own notes, citing no source: 4."
    )
    assert read["/wiki/k8s/nodes.md"].endswith("</read_file>")
    assert "Lines the user wrote" not in read["/find-sources/SKILL.md"]
    assert "Search the user's wiki with `search_wiki` before anything else" in (
        model.requests[0][0].text
    )


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_a_question_the_wiki_covers_is_answered_without_the_web(
    database: Engine,
    sessions: async_sessionmaker[AsyncSession],
    run_id: UUID,
    wiki_api: WikiApi,
    browser: BrowserServer,
    no_web: list[str],
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")

    async def access() -> WikiAccess:
        return wiki_api.access

    async with open_checkout(wiki, access) as checkout:
        earlier = await _reader(sessions, run_id, checkout.path).read(
            "https://example.org/pods", from_user=False
        )
        (checkout.path / "k8s").mkdir()
        (checkout.path / "k8s/pods.md").write_text(f"# Pods\n\n{CONTAINERS}\n")
        await save_checkout(checkout, wiki, access, _no_redo, (), "seed")
    later = _run_of(database, USER)
    model = ScriptedChatModel(
        replies=[
            _call("search_wiki", "call-1", query="pod"),
            _call("read_file", "call-2", file_path="/wiki/k8s/pods.md"),
            _call("reuse_source", "call-3", source_id=PODS_ID),
            AIMessage(CONTAINERS),
        ]
    )

    async with _open(
        RunTokenAuth(_zumi_api(), later, UUID(USER), registered=True),
        model,
        browser,
        wiki,
        run_id=later,
    ) as graph:
        state = await graph.ainvoke(
            {"messages": [HumanMessage("What does a pod run?")]},
            {"configurable": {"thread_id": "t"}},
        )

    reused = next(
        m.text
        for m in model.requests[3]
        if isinstance(m, ToolMessage) and m.tool_call_id == "call-3"
    )
    assert no_web == []
    assert (
        set(
            re.findall(
                r"`(\w+)`",
                Path(wiki_first_middleware.__file__).with_suffix(".md").read_text(),
            )
        )
        <= model.offered_tools[0]
    )
    assert re.match(
        rf"Source {PODS_ID}, lines 1 to 9 of 9\. Read \d{{4}}-\d\d-\d\d \d\d:\d\d "
        r"UTC, shown as read then, without the web\. No later version of its "
        r"source has other text\.",
        reused,
    )
    assert "<reuse_source untrusted>" in reused
    assert [round_["outcome"] for round_ in state["completion_gate"]] == ["passed"]
    with database.connect() as connection:
        read_at = connection.execute(
            text("SELECT read_at FROM research_reads WHERE run_id = :run"),
            {"run": later},
        ).scalar_one()
    assert read_at > earlier.read_at
    assert state["messages"][-1].text == (
        f"{CONTAINERS}\n\nSources, as fetched:\n- {PODS_ID}: Pods, "
        f"https://example.org/pods, read {read_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    )


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_a_contradiction_is_flagged_beside_the_users_line_which_stays_as_written(
    database: Engine,
    run_id: UUID,
    wiki_api: WikiApi,
    browser: BrowserServer,
    web: None,
    tmp_path: Path,
):
    wiki = WikiSettings(dir=tmp_path / "runs")
    await _seed(wiki_api.access, wiki)
    _push_as_user(wiki_api.access, tmp_path, _add_line("A pod runs containers.", NOTE))
    flag = f"> [!warning] The sources say a pod shares a network [{PODS_ID}:4]."
    answer = (
        f"Your note says pods share no network, but a pod shares one [{PODS_ID}:4]."
    )
    model = ScriptedChatModel(
        replies=[
            _call("read_file", "call-1", file_path="/wiki/k8s/pods.md"),
            _call("fetch_source", "call-2", url="https://example.org/pods"),
            _call(
                "edit_file",
                "call-3",
                file_path="/wiki/k8s/pods.md",
                old_string=NOTE,
                new_string="Pods share a network.",
            ),
            AIMessage(answer),
            _call(
                "edit_file",
                "call-4",
                file_path="/wiki/k8s/pods.md",
                old_string="Pods share a network.",
                new_string=f"{NOTE}\n\n{flag}",
            ),
            AIMessage(answer),
        ]
    )

    async with _open(
        RunTokenAuth(_zumi_api(), run_id, UUID(USER), registered=True),
        model,
        browser,
        wiki,
        run_id=run_id,
    ) as graph:
        await graph.ainvoke(
            {"messages": [HumanMessage("Do pods share a network?")]},
            {"configurable": {"thread_id": "t"}},
        )

    read = next(m for m in model.requests[1] if isinstance(m, ToolMessage))
    assert read.text.endswith(
        "Lines the user wrote: 4. Only add new blocks to this page.\n"
        "From you, the user's own notes, citing no source: 4."
    )
    told = model.requests[4][-1]
    assert isinstance(told, HumanMessage)
    assert (
        "k8s/pods.md: the user wrote lines on this page, so you may only add blocks to "
        "it; it changes, deletes, moves or joins this block of the page as it was, "
        f'which must stay as it is, in order: "A pod runs containers.\\n{NOTE}"'
    ) in told.text
    landed = _landed(wiki_api.access, tmp_path)
    assert (landed / "k8s/pods.md").read_text() == PODS.replace(
        "A pod runs containers.\n", f"A pod runs containers.\n{NOTE}\n\n{flag}\n"
    )
    assert _git(landed, "log", "-1", "--format=%an") == "Research agent\n"
    assert "author-mail <kelvin@zumi.invalid>" in _git(
        landed, "blame", "--line-porcelain", "-L", "4,4", "--", "k8s/pods.md"
    )
