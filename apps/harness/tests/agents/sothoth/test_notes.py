import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast, override
from uuid import UUID, uuid4

import jsonpatch
import pytest
from agent_runtime import AgentRuntime, RunEndRead, RunStatusRead
from deepagents.backends import FilesystemBackend
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime
from sqlalchemy import Engine

from src.agents import build_agent, load_agents
from src.agents.sothoth.middlewares import notes_middleware
from src.agents.sothoth.middlewares.notes_middleware import NotesMiddleware
from src.agents.sothoth.middlewares.wiki_middleware import WikiMiddleware
from src.clients.zumi_api import WikiAccess
from src.core.config import BrowserServer, get_settings
from src.core.wiki import WIKI_PERMISSIONS
from tests.agents.sothoth.test_wiki import (
    ARTICLE_ID,
    _call,
    _landed,
    browser,
    web,
    wiki_repo,
)
from tests.agents.zumi.test_zumi import HandingOverChatModel, _app
from tests.clients.test_zumi_api import ZumiApiStandIn, _harness, _serve, _zumi_api
from tests.conftest import DAILY_LIMIT, DATABASE_URL, USER, Realm, ScriptedChatModel
from tests.features.conftest import Event, _events, _thread

__all__ = ["browser", "web", "wiki_repo"]

KAMAL = (
    f"Kamal deploys containers to plain Docker hosts [{ARTICLE_ID}:2]. It is to "
    f"Docker hosts what [[argocd]] is to Kubernetes [{ARTICLE_ID}:2]."
)
NOTED = [
    _call("fetch_source", "call-fetch", url="https://example.org/pods"),
    _call(
        "plan_note",
        "call-plan",
        path="deploy/kamal.md",
        title="Kamal",
        sections=[
            {
                "heading": "What Kamal does",
                "brief": "What Kamal deploys to.",
                "evidence": [f"{ARTICLE_ID}:2"],
            }
        ],
    ),
    _call("write_section", "call-1", path="deploy/kamal.md", heading="What Kamal does"),
]


async def _state_delta(runtime: AgentRuntime, run_id: UUID) -> None:
    """Waits for the run's first STATE_DELTA"""
    async with aclosing(runtime.runs.join_stream(run_id)) as frames:
        async for frame in frames:
            if (
                not isinstance(frame, RunEndRead | RunStatusRead)
                and frame.type == "STATE_DELTA"
            ):
                return


def _writer(section: str) -> ScriptedChatModel:
    """A writer that writes section as deploy/kamal.md's one section"""
    return ScriptedChatModel(replies=[AIMessage(section)])


@dataclass
class WikiApiStandIn(ZumiApiStandIn):
    wiki: WikiAccess | None = None
    """The token the stand-in hands out for the user's wiki, None when it has none"""


@pytest.fixture
def api(
    wiki_repo: WikiAccess, realm: Realm, monkeypatch: pytest.MonkeyPatch
) -> Iterator[WikiApiStandIn]:
    """A Zumi API stand-in that registers runs and hands out the token for wiki_repo,
    which the app's settings point at"""
    found = WikiApiStandIn(realm, wiki=wiki_repo)
    app = _zumi_api(found)

    @app.post("/api/wiki-tokens")
    async def wiki_token(request: Request) -> Response:
        if not _harness(realm, request):
            return Response(status_code=403)
        if (await request.json())["userId"] != USER or found.wiki is None:
            return JSONResponse({"code": "not_found", "message": "No run"}, 404)
        return JSONResponse(found.wiki.model_dump(by_alias=True))

    for url in _serve(app, path=""):
        monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", f"{url}/api/mcp")
        monkeypatch.setenv("ZUMI_HARNESS_MCP__API_URL", url)
        get_settings.cache_clear()
        yield found


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
@pytest.mark.parametrize(
    "thread", [("note", "deploy"), ("general",)], ids=["note", "general"]
)
def test_a_note_with_a_broken_link_is_sent_back_and_its_fix_arrives_as_a_state_delta(
    database: Engine,
    api: WikiApiStandIn,
    browser: BrowserServer,
    web: None,
    wiki_repo: WikiAccess,
    tmp_path: Path,
    thread: tuple[str, ...],
):
    research = ScriptedChatModel(
        replies=[
            *NOTED,
            AIMessage("Kamal deploys containers to Docker hosts."),
            _call(
                "edit_file",
                "call-2",
                file_path="/wiki/deploy/kamal.md",
                old_string="[[argocd]]",
                new_string="ArgoCD",
            ),
            AIMessage("Kamal deploys containers to Docker hosts."),
        ]
    )

    with _app(
        HandingOverChatModel(replies=[]), research, browser, writer=_writer(KAMAL)
    ) as client:
        response = client.post(
            "/runs",
            headers=api.realm.headers(),
            json={
                "threadId": _thread(client, api.realm, *thread),
                "runId": str(uuid4()),
                "messages": [{"id": "m", "role": "user", "content": "Note Kamal."}],
                "forwardedProps": {"dailyLimit": DAILY_LIMIT, "mode": "research"},
            },
        )
    events = [event for _, event in _events(response)]

    state = [e for e in events if e["type"] in ("STATE_SNAPSHOT", "STATE_DELTA")]
    assert state[0] == {**state[0], "type": "STATE_SNAPSHOT", "snapshot": {"notes": {}}}
    assert [e["delta"] for e in state[1:]] == [
        [
            {
                "op": "add",
                "path": "/notes/deploy~1kamal.md",
                "value": [
                    "# Kamal",
                    "\n\n## What Kamal does",
                    f"\n\nKamal deploys containers to plain Docker hosts [{ARTICLE_ID}:2].",
                    f" It is to Docker hosts what [[argocd]] is to Kubernetes [{ARTICLE_ID}:2].",
                    "\n",
                ],
            }
        ],
        [
            {
                "op": "replace",
                "path": "/notes/deploy~1kamal.md/3",
                "value": f" It is to Docker hosts what ArgoCD is to Kubernetes [{ARTICLE_ID}:2].",
            }
        ],
    ]
    sent_back = research.requests[4][-1]
    assert isinstance(sent_back, HumanMessage)
    assert "deploy/kamal.md: it links to pages that don't exist: [[argocd]]." in (
        sent_back.text
    )
    landed = (_landed(wiki_repo, tmp_path) / "deploy/kamal.md").read_text()
    shown = jsonpatch.apply_patch(
        state[0]["snapshot"], [op for e in state[1:] for op in e["delta"]]
    )
    assert (
        "".join(shown["notes"]["deploy/kamal.md"])
        == landed
        == f"# Kamal\n\n## What Kamal does\n\n{KAMAL}\n".replace("[[argocd]]", "ArgoCD")
    )
    assert [
        e["delta"]
        for e in events
        if e["type"] == "TEXT_MESSAGE_CONTENT" and e["metadata"]["agent"] != "zumi"
    ] == ["Kamal deploys containers to Docker hosts."]


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_research_turn_without_the_wiki_leaves_the_client_no_notes(
    database: Engine,
    api: WikiApiStandIn,
    browser: BrowserServer,
    web: None,
    wiki_repo: WikiAccess,
):
    research = ScriptedChatModel(
        replies=[
            *NOTED,
            AIMessage("Kamal deploys containers to Docker hosts."),
            AIMessage("Kamal deploys containers to Docker hosts."),
        ]
    )
    writer = _writer(KAMAL.replace("[[argocd]]", "ArgoCD"))

    with _app(
        HandingOverChatModel(replies=[]), research, browser, writer=writer
    ) as client:
        thread = _thread(client, api.realm)
        shown: list[object] = []
        for wiki in (wiki_repo, None):
            api.wiki = wiki
            response = client.post(
                "/runs",
                headers=api.realm.headers(),
                json={
                    "threadId": thread,
                    "runId": str(uuid4()),
                    "messages": [{"id": "m", "role": "user", "content": "Kamal?"}],
                    "forwardedProps": {"dailyLimit": DAILY_LIMIT, "mode": "research"},
                },
            )
            state: dict[str, object] = {}
            for _, event in _events(response):
                if event["type"] == "STATE_SNAPSHOT":
                    state = event["snapshot"]
                elif event["type"] == "STATE_DELTA":
                    state = jsonpatch.apply_patch(state, event["delta"])
            shown.append(state)

    assert shown == [
        {
            "notes": {
                "deploy/kamal.md": [
                    "# Kamal",
                    "\n\n## What Kamal does",
                    f"\n\nKamal deploys containers to plain Docker hosts [{ARTICLE_ID}:2].",
                    f" It is to Docker hosts what ArgoCD is to Kubernetes [{ARTICLE_ID}:2].",
                    "\n",
                ]
            }
        },
        {"notes": {}},
    ]


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
def test_a_normal_turn_after_a_research_turn_sends_no_notes(
    database: Engine, api: WikiApiStandIn, browser: BrowserServer, web: None
):
    research = ScriptedChatModel(
        replies=[*NOTED, AIMessage("Kamal deploys containers to Docker hosts.")]
    )
    zumi = HandingOverChatModel(replies=[AIMessage("You asked about Kamal.")])
    writer = _writer(KAMAL.replace("[[argocd]]", "ArgoCD"))

    with _app(zumi, research, browser, writer=writer) as client:
        thread = _thread(client, api.realm)
        types: list[list[str]] = []
        for mode in ("research", "normal"):
            response = client.post(
                "/runs",
                headers=api.realm.headers(),
                json={
                    "threadId": thread,
                    "runId": str(uuid4()),
                    "messages": [{"id": "m", "role": "user", "content": "Kamal?"}],
                    "forwardedProps": {"dailyLimit": DAILY_LIMIT, "mode": mode},
                },
            )
            types.append(
                [
                    event["type"]
                    for _, event in _events(response)
                    if event["type"] in ("STATE_SNAPSHOT", "STATE_DELTA")
                ]
            )

    assert types == [["STATE_SNAPSHOT", "STATE_DELTA"], []]


class _StuckChatModel(ScriptedChatModel):
    stuck: threading.Event
    """Set when the model is called for its last reply, which then waits until
    cancelled"""

    @override
    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        if len(self.requests) == len(self.replies) - 1:
            self.stuck.set()
            await asyncio.sleep(600)
        for chunk in self._stream(messages, *args, **kwargs):
            yield chunk


def _shown(events: list[Event]) -> dict[str, object]:
    """The shared state the client shows after events"""
    state: dict[str, object] = {}
    for event in events:
        if event["type"] == "STATE_SNAPSHOT":
            state = event["snapshot"]
        elif event["type"] == "STATE_DELTA":
            state = jsonpatch.apply_patch(state, event["delta"])
    return state


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
@pytest.mark.parametrize(
    "thread", [("note", "deploy"), ("general",)], ids=["note", "general"]
)
@pytest.mark.parametrize("cancelled", [False, True], ids=["save fails", "cancelled"])
def test_a_research_turn_that_keeps_no_notes_ends_showing_the_saved_ones(
    database: Engine,
    api: WikiApiStandIn,
    browser: BrowserServer,
    web: None,
    thread: tuple[str, ...],
    cancelled: bool,
):
    replies: list[AIMessage] = [
        *NOTED,
        AIMessage("Kamal deploys containers to Docker hosts."),
    ]
    stuck = threading.Event()
    research = (
        _StuckChatModel(replies=replies, stuck=stuck)
        if cancelled
        else ScriptedChatModel(replies=replies)
    )

    with (
        _app(
            HandingOverChatModel(replies=[]), research, browser, writer=_writer(KAMAL)
        ) as client,
        ThreadPoolExecutor(1) as pool,
    ):
        run_id = str(uuid4())
        streamed = pool.submit(
            client.post,
            "/runs",
            headers=api.realm.headers(),
            json={
                "threadId": _thread(client, api.realm, *thread),
                "runId": run_id,
                "messages": [{"id": "m", "role": "user", "content": "Kamal?"}],
                "forwardedProps": {"dailyLimit": DAILY_LIMIT, "mode": "research"},
            },
        )
        if cancelled:
            assert stuck.wait(10)
            runtime = cast(FastAPI, client.app).state.runner.runtime
            client.portal.call(_state_delta, runtime, UUID(run_id))
            client.post(f"/runs/{run_id}/cancel", headers=api.realm.headers())
        events = [event for _, event in _events(streamed.result(30))]
        replayed = [
            event
            for _, event in _events(
                client.get(f"/runs/{run_id}/events", headers=api.realm.headers())
            )
        ]

    assert events[-1]["type"] == "RUN_FINISHED"
    assert events[-1].get("outcome") == ({"type": "cancelled"} if cancelled else None)
    states = [i for i, event in enumerate(events) if event["type"].startswith("STATE")]
    assert list(_shown(events[: states[-1]])["notes"]) == ["deploy/kamal.md"]
    assert events[states[-1]]["type"] == (
        "STATE_SNAPSHOT" if cancelled else "STATE_DELTA"
    )
    assert not _shown(events).get("notes")
    assert replayed == events


async def test_the_notes_hold_each_page_a_research_call_wrote_sentence_by_sentence(
    tmp_path: Path,
):
    settings = get_settings()
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s/old.md").write_text("# Old\n\nKept as it is.\n")
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {
                            "file_path": "/wiki/k8s/a.md",
                            "content": "Pods run containers. Nodes run pods.\n",
                        },
                        "id": "call-1",
                    },
                    {
                        "name": "write_file",
                        "args": {"file_path": "/wiki/k8s/b.md", "content": "B."},
                        "id": "call-2",
                    },
                    {
                        "name": "edit_file",
                        "args": {
                            "file_path": "/wiki/k8s/old.md",
                            "old_string": "Missing.",
                            "new_string": "New.",
                        },
                        "id": "call-3",
                    },
                    {
                        "name": "write_file",
                        "args": {"file_path": "/wiki/k8s/c.canvas", "content": "{}"},
                        "id": "call-4",
                    },
                ],
            ),
            AIMessage("Written."),
            AIMessage("Nothing to write."),
        ]
    )
    graph = build_agent(
        load_agents(settings.agents, settings.models)["sothoth"],
        model=model,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        middleware=[NotesMiddleware(tmp_path, max_chars=1000)],
        routes={"/wiki/": FilesystemBackend(root_dir=tmp_path, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    ).copy(update={"checkpointer": InMemorySaver()})
    thread = {"configurable": {"thread_id": "t"}}

    first = await graph.ainvoke({"messages": [HumanMessage("Note A and B.")]}, thread)
    second = await graph.ainvoke({"messages": [HumanMessage("Anything new?")]}, thread)

    assert first["notes"] == {
        "k8s/a.md": ["Pods run containers.", " Nodes run pods.", "\n"],
        "k8s/b.md": ["B."],
    }
    assert second["notes"] == {}


class _StopAfterSave(AgentMiddleware):
    @override
    async def aafter_agent(self, state: AgentState, runtime: Runtime) -> None:
        raise RuntimeError("The run stopped after its save")


async def test_the_step_that_saves_the_wiki_keeps_the_notes_as_it_saved_them(
    tmp_path: Path,
):
    settings = get_settings()
    model = ScriptedChatModel(
        replies=[
            _call("write_file", "call-1", file_path="/wiki/k8s/a.md", content="Draft."),
            AIMessage("Written."),
        ]
    )

    async def save() -> None:
        (tmp_path / "k8s/a.md").write_text("Merged.")

    notes = NotesMiddleware(tmp_path, max_chars=1000)
    graph = build_agent(
        load_agents(settings.agents, settings.models)["sothoth"],
        model=model,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        middleware=[
            _StopAfterSave(),
            notes,
            WikiMiddleware(save, 1, notes.saved, notes.unsaved),
        ],
        routes={"/wiki/": FilesystemBackend(root_dir=tmp_path, virtual_mode=True)},
        permissions=WIKI_PERMISSIONS,
    ).copy(update={"checkpointer": InMemorySaver()})
    thread = {"configurable": {"thread_id": "t"}}

    with pytest.raises(RuntimeError, match="after its save"):
        await graph.ainvoke({"messages": [HumanMessage("Note A.")]}, thread)

    state = await graph.aget_state(thread)
    assert state.values["saved_notes"] == {"k8s/a.md": ["Merged."]}


@pytest.mark.parametrize(
    ("page", "shown"),
    [
        (
            b"# T\r\nUser line.\rLone CR. Bad \xff byte.\r\n",
            "# T\r\nUser line.\rLone CR. Bad � byte.\r\n",
        ),
        ("# Café\r\n\r\nOne.\rTwo.\r\n".encode(), "# Café\r\n\r\nOne.\rTwo.\r\n"),
    ],
)
async def test_a_page_shows_as_its_text_with_its_line_ends_and_any_bad_byte_as_ufffd(
    tmp_path: Path, page: bytes, shown: str
):
    (tmp_path / "p.md").write_bytes(page)

    update = await NotesMiddleware(tmp_path, max_chars=1000).saved(
        {"messages": [], "notes": {"p.md": []}}
    )

    assert "".join(update["notes"]["p.md"]) == shown


async def test_a_page_past_what_the_notes_hold_shows_as_none(tmp_path: Path):
    for page, text in {
        "a.md": "A one.",
        "b.md": "B is far too long.",
        "c.md": "C.",
    }.items():
        (tmp_path / page).write_text(text)

    update = await NotesMiddleware(tmp_path, max_chars=10).saved(
        {"messages": [], "notes": {"a.md": [], "b.md": [], "c.md": []}}
    )

    assert update["notes"] == {"a.md": ["A one."], "b.md": None, "c.md": ["C."]}


async def test_the_notes_split_only_a_changed_page_and_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "a.md").write_text("A one. A two.")
    (tmp_path / "b.md").write_text("B one. B two.")
    split: list[str] = []
    splitting = threading.Event()
    ticked = threading.Event()
    claims = notes_middleware.claims

    def claims_once_the_loop_ticks(text: str):
        split.append(text)
        splitting.set()
        assert ticked.wait(5), "the event loop stood still"
        return claims(text)

    async def ticker() -> None:
        while not splitting.is_set():
            await asyncio.sleep(0.01)
        ticked.set()

    monkeypatch.setattr(notes_middleware, "claims", claims_once_the_loop_ticks)
    ticking = asyncio.create_task(ticker())
    update = await NotesMiddleware(tmp_path, max_chars=1000).saved(
        {"messages": [], "notes": {"a.md": ["A one.", " A two."], "b.md": ["B one."]}}
    )
    await ticking

    assert update["notes"] == {
        "a.md": ["A one.", " A two."],
        "b.md": ["B one.", " B two."],
    }
    assert split == ["B one. B two."]
