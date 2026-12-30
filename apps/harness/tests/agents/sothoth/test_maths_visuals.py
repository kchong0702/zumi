import base64
import json
import re
import shutil
import tomllib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, override
from uuid import UUID, uuid4

import pytest
from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.agents import build_agent, load_agents
from src.agents.sothoth.tools import animate_maths_tool, draw_plot_tool
from src.agents.sothoth.wiki_middleware import WikiMiddleware
from src.app.container import sothoth as sothoth_container
from src.app.container.sothoth import open_sothoth
from src.clients.zumi_api import RunTokenAuth, WikiAccess
from src.core.config import BrowserServer, SandboxSettings, WikiSettings, get_settings
from src.core.wiki import WIKI_PERMISSIONS
from src.db import create_engine
from src.infrastructure.experiments import ExperimentSlots
from src.infrastructure.visuals import ScenePlan
from src.infrastructure.wiki import open_checkout, page_checks, save_checkout
from tests.agents.sothoth.test_sources import _saved_nothing
from tests.agents.sothoth.test_wiki import (
    RUN_ID,
    WikiApi,
    _call,
    _landed_with_lfs,
    _no_redo,
    _zumi_api,
    browser,
    wiki_api,
    wiki_repo,
)
from tests.conftest import (
    DATABASE_URL,
    USER,
    ScriptedChatModel,
    support_verdict,
    topic_tags,
)
from tests.infrastructure.sources.conftest import FakeSandbox, started

__all__ = ["browser", "wiki_api", "wiki_repo"]

SKILL = Path(__file__).parents[3] / "src/agents/sothoth/skills/maths-visuals/SKILL.md"
STYLE = Path(__file__).parents[3] / "sandbox/visuals_style.toml"
GIF = b"GIF89a the scene"
PNG = b"\x89PNG the parabola"
OBJECTS = [
    {"kind": "maths", "id": "rule", "latex": "(x^2)' = 2x", "at": (0, 0)},
    {"kind": "text", "id": "label", "text": "power rule", "at": (0, 0)},
]
OVERLAPPING = {
    "objects": OBJECTS,
    "steps": [{"action": "show", "ids": ["rule", "label"]}],
}
APART = {
    "objects": [OBJECTS[0], {**OBJECTS[1], "at": (0, -1.5)}],
    "steps": [{"action": "show", "ids": ["rule", "label"]}],
}
SECTION = "# Power rule\n\n## The rule\n\nThe derivative of $x^2$ is $2x$.\n"
"""The note as write_section wrote its one section"""

VISUALS = (
    "$$\n\\frac{d}{dx} x^2 = 2x \\foo\n$$\n\n![[maths/power-rule.gif]]\n\n"
    "![[maths/parabola.png]]\n"
)
"""What the agent adds after the section with edit_file"""


def _scene(*frames: dict[str, Any]) -> bytes:
    return json.dumps(
        {"error": "", "frame_width": 14, "frame_height": 8, "frames": frames}
    ).encode()


class ScriptedSandbox(BaseSandbox):
    def __init__(self, results: list[bytes], files: dict[str, bytes]) -> None:
        """A sandbox whose result.json is each of results in turn and whose other
        files are files, by name"""
        self.results = results
        self.files = files
        self.uploaded: list[tuple[str, bytes]] = []

    @property
    @override
    def id(self) -> str:
        return "scripted"

    @override
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        taken = re.search(r"head -c \d+ (\S+)", command)
        if taken is None:
            return ExecuteResponse(output="", exit_code=0)
        name = Path(taken[1]).name
        content = self.results.pop(0) if name == "result.json" else self.files[name]
        return ExecuteResponse(output=base64.b64encode(content).decode(), exit_code=0)

    @override
    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        self.uploaded += files
        return [FileUploadResponse(path=path) for path, _ in files]

    @override
    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        raise AssertionError("files are taken from the sandbox with head")

    def plans(self) -> list[ScenePlan]:
        return [
            ScenePlan.model_validate_json(content)
            for path, content in self.uploaded
            if path.endswith("/plan.json")
        ]


def _started(sandbox: ScriptedSandbox):
    async def start() -> ScriptedSandbox:
        return sandbox

    return start


@pytest.mark.skipif(shutil.which("git-lfs") is None, reason="git-lfs is not installed")
@pytest.mark.parametrize("wiki_repo", ["bare repo"], indirect=True)
async def test_an_overlapping_scene_is_repaired_and_an_equation_and_plot_land_in_a_note(
    wiki_repo: WikiAccess, tmp_path: Path
):
    settings = get_settings()
    wiki = WikiSettings(dir=tmp_path / "runs")
    sandbox = ScriptedSandbox(
        [
            _scene(
                {
                    "step": 0,
                    "t": 0.4,
                    "boxes": {"rule": (-1, -0.2, 1, 0.3), "label": (-1, -0.2, 1, 0.2)},
                }
            ),
            _scene(
                {
                    "step": 0,
                    "t": 1,
                    "boxes": {"rule": (-1, -0.2, 1, 0.3), "label": (-1, -1.7, 1, -1.3)},
                }
            ),
            b'{"error": ""}',
        ],
        {"scene.gif": GIF, "plot.png": PNG},
    )
    model = ScriptedChatModel(
        replies=[
            _call("read_file", "call-1", file_path="/maths-visuals/SKILL.md"),
            _call(
                "animate_maths",
                "call-2",
                path="/wiki/maths/power-rule.gif",
                plan=OVERLAPPING,
            ),
            _call(
                "animate_maths", "call-3", path="/wiki/maths/power-rule.gif", plan=APART
            ),
            _call(
                "draw_plot",
                "call-4",
                path="/wiki/maths/parabola.png",
                code="x = np.linspace(-2, 2)\nplt.plot(x, x**2)",
            ),
            _call(
                "edit_file",
                "call-5",
                file_path="/wiki/maths/power-rule.md",
                old_string="is $2x$.\n",
                new_string=f"is $2x$.\n\n{VISUALS}",
            ),
            AIMessage("The derivative of x squared is 2x."),
            _call(
                "edit_file",
                "call-6",
                file_path="/wiki/maths/power-rule.md",
                old_string=" \\foo",
                new_string="",
            ),
            AIMessage("The derivative of x squared is 2x."),
        ]
    )

    async def access() -> WikiAccess:
        return wiki_repo

    written: set[Path] = set()
    async with open_checkout(wiki, access) as checkout:
        (checkout.path / "maths").mkdir()
        (checkout.path / "maths/power-rule.md").write_text(SECTION)
        await build_agent(
            load_agents(settings.agents, settings.models)["sothoth"],
            model=model,
            recursion_limit=load_agents(settings.agents, settings.models)[
                "sothoth"
            ].profile.recursion_limit,
            skill_tools=[
                draw_plot_tool(
                    _started(sandbox), checkout.path, settings.visuals, written
                ),
                animate_maths_tool(
                    _started(sandbox),
                    checkout.path,
                    settings.visuals,
                    settings.maths,
                    written,
                ),
            ],
            middleware=[
                WikiMiddleware(
                    lambda: save_checkout(
                        checkout,
                        wiki,
                        access,
                        _no_redo,
                        page_checks(settings.maths),
                        "edits",
                    ),
                    wiki.max_save_repairs,
                    _saved_nothing,
                    _saved_nothing,
                )
            ],
            routes={
                "/wiki/": FilesystemBackend(root_dir=checkout.path, virtual_mode=True)
            },
            permissions=WIKI_PERMISSIONS,
        ).ainvoke({"messages": [HumanMessage("Note the power rule.")]})

    overlapped = model.requests[2][-1]
    assert isinstance(overlapped, ToolMessage)
    assert overlapped.status == "error"
    assert overlapped.text.endswith(
        "frame:\n- In step 1 (show), 0.4 s in, label label (x -1 to 1, y -0.2 to "
        "0.2) overlaps label rule (x -1 to 1, y -0.2 to 0.3)"
    )
    assert sandbox.plans() == [
        ScenePlan.model_validate(OVERLAPPING),
        ScenePlan.model_validate(APART),
    ]
    repaired = model.requests[3][-1]
    assert repaired.text == (
        "Saved /wiki/maths/power-rule.gif. Embed it in a note with "
        "![[maths/power-rule.gif]]."
    )
    told = model.requests[6][-1]
    assert isinstance(told, HumanMessage)
    assert (
        "maths/power-rule.md: MathJax can't render $$\n\\frac{d}{dx} x^2 = 2x \\foo\n"
        "$$: Undefined control sequence \\foo" in told.text
    )
    landed = _landed_with_lfs(wiki_repo, tmp_path)
    assert (landed / "maths/power-rule.md").read_text() == (
        f"{SECTION}\n{VISUALS}".replace(" \\foo", "")
    )
    assert (landed / "maths/power-rule.gif").read_bytes() == GIF
    assert (landed / "maths/parabola.png").read_bytes() == PNG


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("maths/a.png", "maths/a.png is no file the wiki can take"),
        ("/wiki/../a.png", "/wiki/../a.png is no file the wiki can take"),
        ("/wiki/.obsidian/a.png", "/wiki/.obsidian/a.png is no file the wiki can take"),
        ("/wiki/Sources/a.png", "/wiki/Sources/a.png is no file the wiki can take"),
        ("/wiki//etc/a.png", "/wiki//etc/a.png is no file the wiki can take"),
        ("/wiki/", "/wiki/ is no file the wiki can take"),
        ("/wiki/maths/a.svg", "/wiki/maths/a.svg must end in .png or .gif"),
        ("/wiki/out/a.png", "/wiki/out/a.png passes through a link"),
    ],
)
async def test_a_plot_path_the_wiki_cant_take_fails_before_drawing(
    tmp_path: Path, path: str, reason: str
):
    root = tmp_path / "wiki"
    root.mkdir()
    (root / "out").symlink_to(tmp_path)

    async def unstarted() -> ScriptedSandbox:
        raise AssertionError("the sandbox started")

    answer = await draw_plot_tool(
        unstarted, root, get_settings().visuals, set()
    ).ainvoke({"path": path, "code": "plt.plot([1])"})

    assert answer.startswith(reason)
    assert list(tmp_path.rglob("a.*")) == []


async def test_a_drawing_over_a_wiki_file_the_run_didnt_draw_fails_before_drawing(
    tmp_path: Path,
):
    (tmp_path / "maths").mkdir()
    (tmp_path / "maths/figure.png").write_bytes(b"the user's figure")

    async def unstarted() -> ScriptedSandbox:
        raise AssertionError("the sandbox started")

    answer = await draw_plot_tool(
        unstarted, tmp_path, get_settings().visuals, set()
    ).ainvoke({"path": "/wiki/maths/figure.png", "code": "plt.plot([1])"})

    assert answer == (
        "/wiki/maths/figure.png is already in the wiki and this run didn't draw it, so "
        "it can't be drawn over. Draw to a new file."
    )
    assert (tmp_path / "maths/figure.png").read_bytes() == b"the user's figure"


async def test_the_run_draws_again_over_its_own_drawing(tmp_path: Path):
    tool = draw_plot_tool(
        started(FakeSandbox({"result.json": b'{"error": ""}', "plot.png": PNG})),
        tmp_path,
        get_settings().visuals,
        set(),
    )

    for _ in range(2):
        answer = await tool.ainvoke(
            {"path": "/wiki/maths/figure.png", "code": "plt.plot([1])"}
        )
        assert answer.startswith("Saved /wiki/maths/figure.png.")
    assert (tmp_path / "maths/figure.png").read_bytes() == PNG


async def test_a_scene_plan_out_of_order_goes_back_to_the_model_before_drawing(
    tmp_path: Path,
):
    settings = get_settings()

    async def unstarted() -> ScriptedSandbox:
        raise AssertionError("the sandbox started")

    model = ScriptedChatModel(
        replies=[
            _call(
                "animate_maths",
                "call-1",
                path="/wiki/a.gif",
                plan={
                    "objects": OBJECTS,
                    "steps": [{"action": "hide", "ids": ["rule"]}],
                },
            ),
            AIMessage("No animation."),
        ]
    )

    await build_agent(
        load_agents(settings.agents, settings.models)["sothoth"],
        model=model,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        tools=[
            animate_maths_tool(
                unstarted, tmp_path, settings.visuals, settings.maths, set()
            )
        ],
    ).ainvoke({"messages": [HumanMessage("Animate the power rule.")]})

    refused = model.requests[1][-1]
    assert isinstance(refused, ToolMessage)
    assert refused.status == "error"
    assert "Step 1 acts on rule, which isn't showing" in refused.text


def test_the_skill_gives_the_style_files_frame():
    frame = tomllib.loads(STYLE.read_text())["frame"]

    assert (
        f"The frame runs from x {-frame['width'] // 2} to {frame['width'] // 2} and y "
        f"{-frame['height'] // 2} to {frame['height'] // 2}, with 0, 0 at its centre."
        in SKILL.read_text()
    )


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
@pytest.mark.parametrize("wiki_repo", ["bare repo"], indirect=True)
async def test_sothoth_draws_in_a_visuals_sandbox_without_internet_when_e2b_can(
    database: Engine,
    wiki_api: WikiApi,
    browser: BrowserServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    settings = get_settings()
    sandbox = ScriptedSandbox([b'{"error": ""}'], {"plot.png": PNG})
    opened: list[tuple[SandboxSettings, str]] = []

    class Drawing:
        backend = staticmethod(_started(sandbox))

    @asynccontextmanager
    async def open_sandbox(
        settings: SandboxSettings, template: str, *args: Any, **options: Any
    ) -> AsyncIterator[Drawing]:
        opened.append((settings, template))
        yield Drawing()

    monkeypatch.setattr(sothoth_container, "open_sandbox", open_sandbox)
    model = ScriptedChatModel(
        replies=[
            _call("read_file", "call-1", file_path="/maths-visuals/SKILL.md"),
            _call(
                "draw_plot",
                "call-2",
                path="/wiki/maths/parabola.png",
                code="plt.plot([1, 4, 9])",
            ),
            AIMessage("Drawn."),
        ]
    )

    async with open_sothoth(
        RUN_ID,
        RunTokenAuth(_zumi_api(), RUN_ID, UUID(USER), registered=True),
        uuid4(),
        agent=load_agents(settings.agents, settings.models)["sothoth"],
        model=lambda: model,
        summarization_model=lambda: model,
        model_router=list,
        model_middleware=list,
        recursion_limit=load_agents(settings.agents, settings.models)[
            "sothoth"
        ].profile.recursion_limit,
        checkpointer=InMemorySaver,
        browser=browser,
        mcp=settings.mcp.model_copy(update={"url": None}),
        wiki=WikiSettings(dir=tmp_path / "runs"),
        merge_model=lambda: ScriptedChatModel(replies=[]),
        sessions=async_sessionmaker(create_engine(settings.database)),
        sources=settings.sources,
        sandbox=settings.sandbox,
        e2b_api_key=SecretStr("e2b-key"),
        gate=settings.completion_gate,
        note_model=lambda: pytest.fail("no page is noted"),
        writer_model=lambda: pytest.fail("no section is written"),
        support_model=lambda: ScriptedChatModel(replies=[support_verdict("supported")]),
        memory=None,
        store=InMemoryStore,
        label_model=lambda: ScriptedChatModel(replies=[topic_tags()]),
        learner=settings.learner,
        mark_model=lambda: ScriptedChatModel(replies=[]),
        quiz=settings.quiz,
        crossref=settings.crossref,
        deep_research=settings.deep_research,
        quick_research=settings.quick_research,
        spend=settings.spend,
        grader=None,
        grader_model=lambda: ScriptedChatModel(replies=[]),
        experiments=settings.experiments,
        slots=ExperimentSlots(settings.experiments),
        diagrams=settings.diagrams,
        pictures=settings.pictures,
        visuals=settings.visuals,
        maths=settings.maths,
        refresh=settings.source_refresh,
    ) as graph:
        await graph.ainvoke(
            {"messages": [HumanMessage("Plot x squared.")]},
            {"configurable": {"thread_id": "t"}},
        )

    visuals = next(found for found in opened if found[1] == "zumi-visuals")
    assert visuals[0].internet is False
    assert "draw_plot" not in model.offered_tools[0]
    assert {"draw_plot", "animate_maths"} <= model.offered_tools[1]
    assert model.requests[2][-1].text == (
        "Saved /wiki/maths/parabola.png. Embed it in a note with "
        "![[maths/parabola.png]]."
    )
    assert (
        _landed_with_lfs(wiki_api.access, tmp_path) / "maths/parabola.png"
    ).read_bytes() == PNG
