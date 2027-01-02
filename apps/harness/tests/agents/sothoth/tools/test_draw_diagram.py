import base64
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from deepagents.backends.protocol import ExecuteResponse, FileUploadResponse
from langchain_core.messages import AIMessage, ToolMessage

from src.agents.sothoth.tools import draw_diagram_tool
from src.core.config import DiagramSettings
from src.infrastructure.diagrams import DiagramSpec, Rendered
from src.infrastructure.diagrams.fallbacks import drawio_from_layout
from src.infrastructure.wiki.checks import links_work
from tests.agents.sothoth.test_wiki import _call
from tests.conftest import ScriptedChatModel
from tests.infrastructure.diagrams.conftest import FIXTURES
from tests.infrastructure.diagrams.test_diagram_checks import SPEC

PATH = "/wiki/k8s/ingress.drawio.svg"


def _xml(name: str) -> str:
    """The fixture's draw.io XML"""
    return (FIXTURES / f"{name}.xml").read_text()


@dataclass
class DrawSandbox:
    drawings: dict[str, str]
    """The fixture each XML draws to"""

    layout: bytes = b""
    """What Graphviz lays the dot graph out as"""

    files: dict[str, bytes] = field(default_factory=dict)
    """The files of the last upload, by name"""

    drawn: list[str] = field(default_factory=list)
    """The fixture each drawing drew"""

    async def aupload_files(
        self, files: list[tuple[str, bytes]]
    ) -> list[FileUploadResponse]:
        """Keeps the upload's files by name"""
        self.files = {Path(path).name: content for path, content in files}
        return [FileUploadResponse(path=path) for path, _ in files]

    async def aexecute(
        self, command: str, timeout: int | None = None
    ) -> ExecuteResponse:
        """Draws the uploaded XML as its fixture did, or lays out the dot graph"""
        if "diagram.dot" in self.files:
            output = self.layout
        else:
            name = self.drawings.get(self.files["diagram.xml"].decode())
            if name is None:
                return ExecuteResponse(output="", exit_code=1)
            self.drawn.append(name)
            output = (FIXTURES / f"{name}.json").read_bytes()
        return ExecuteResponse(output=base64.b64encode(output).decode(), exit_code=0)


def _tool(diagrammer: ScriptedChatModel, sandbox: DrawSandbox, wiki: Path, **settings):
    """draw_diagram on the scripted diagrammer, sandbox and wiki"""

    async def started() -> DrawSandbox:
        return sandbox

    return draw_diagram_tool(
        lambda: diagrammer,
        [],
        20,
        started,
        wiki,
        DiagramSettings(**settings),
    )


async def _draw(tool, spec: DiagramSpec = SPEC) -> str:
    """What draw_diagram answers for spec"""
    return await tool.ainvoke({"path": PATH, "spec": spec.model_dump()})


async def test_a_spec_draws_to_a_drawio_svg_that_passes_every_check(tmp_path: Path):
    diagrammer = ScriptedChatModel(
        replies=[
            _call("render_diagram", "r1", xml=_xml("good")),
            AIMessage("I guessed nothing."),
        ]
    )
    sandbox = DrawSandbox({_xml("good"): "good"})

    answer = await _draw(_tool(diagrammer, sandbox, tmp_path), SPEC)

    assert answer == (
        f"Drew {PATH}. Embed it in the note where it belongs as"
        " ![[k8s/ingress.drawio.svg]].\n\nI guessed nothing."
    )
    saved = (tmp_path / "k8s" / "ingress.drawio.svg").read_text()
    assert saved.startswith("<svg") and "content=" in saved
    assert SPEC.model_dump_json(indent=1) in diagrammer.requests[0][-1].text


async def test_a_drawing_with_an_overlapping_label_is_sent_back_and_repaired(
    tmp_path: Path,
):
    diagrammer = ScriptedChatModel(
        replies=[
            _call("render_diagram", "r1", xml=_xml("label")),
            _call("render_diagram", "r2", xml=_xml("good")),
            AIMessage("I guessed nothing."),
        ]
    )
    sandbox = DrawSandbox({_xml("label"): "label", _xml("good"): "good"})

    answer = await _draw(_tool(diagrammer, sandbox, tmp_path))

    sent_back = diagrammer.requests[1][-1]
    assert isinstance(sent_back, ToolMessage)
    assert sent_back.text == (
        "It fails:\n- The label of ingress overlaps box service.\n"
        "- Arrow routes passes through the label of ingress."
    )
    assert sandbox.drawn == ["label", "good"]
    assert answer.startswith(f"Drew {PATH}.")
    assert (tmp_path / "k8s" / "ingress.drawio.svg").read_text() == (
        Rendered.model_validate_json((FIXTURES / "good.json").read_text()).svg
    )


@pytest.mark.parametrize(
    ("xml", "settings", "told"),
    [
        ("<slow", {}, "The sandbox could not draw the diagram"),
        (_xml("label"), {"max_bytes": 9860}, "The drawing is bigger than 9860 bytes"),
    ],
)
async def test_a_render_the_sandbox_cannot_finish_is_sent_back_and_repaired(
    tmp_path: Path, xml: str, settings: dict[str, int], told: str
):
    diagrammer = ScriptedChatModel(
        replies=[
            _call("render_diagram", "r1", xml=xml),
            _call("render_diagram", "r2", xml=_xml("good")),
            AIMessage("I guessed nothing."),
        ]
    )
    sandbox = DrawSandbox({_xml("label"): "label", _xml("good"): "good"})

    answer = await _draw(_tool(diagrammer, sandbox, tmp_path, **settings))

    sent_back = diagrammer.requests[1][-1]
    assert isinstance(sent_back, ToolMessage)
    assert sent_back.text == f"{told}. Fix the XML and render again."
    assert answer == (
        f"Drew {PATH}. Embed it in the note where it belongs as"
        " ![[k8s/ingress.drawio.svg]].\n\nI guessed nothing."
    )


def _renders(*names: str) -> AIMessage:
    """One turn that renders each fixture's XML, in order"""
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "render_diagram", "args": {"xml": _xml(name)}, "id": f"r{index}"}
            for index, name in enumerate(names)
        ],
    )


async def test_renders_in_one_turn_keep_the_last_one_s_drawing(tmp_path: Path):
    diagrammer = ScriptedChatModel(
        replies=[_renders("label", "good"), AIMessage("I guessed nothing.")]
    )
    sandbox = DrawSandbox({_xml("label"): "label", _xml("good"): "good"})

    answer = await _draw(_tool(diagrammer, sandbox, tmp_path))

    assert sorted(sandbox.drawn) == ["good", "label"]
    assert answer.endswith("![[k8s/ingress.drawio.svg]].\n\nI guessed nothing.")
    assert (tmp_path / "k8s" / "ingress.drawio.svg").read_text() == (
        Rendered.model_validate_json((FIXTURES / "good.json").read_text()).svg
    )


async def test_renders_in_one_turn_stop_at_max_renders(tmp_path: Path):
    diagrammer = ScriptedChatModel(
        replies=[_renders("label", "label", "good"), AIMessage("I could not fix it.")]
    )
    sandbox = DrawSandbox({_xml("label"): "label", _xml("good"): "good"})

    await _draw(_tool(diagrammer, sandbox, tmp_path, max_renders=2))

    answered = [m for m in diagrammer.requests[1] if isinstance(m, ToolMessage)]
    assert sandbox.drawn == ["label", "label"]
    assert answered[2].text == "You rendered 2 times, the most allowed. Stop now."


async def test_a_hopeless_drawing_falls_back_to_graphviz(tmp_path: Path):
    diagrammer = ScriptedChatModel(
        replies=[
            *(_call("render_diagram", f"r{n}", xml=_xml("label")) for n in range(4)),
            AIMessage("I could not fix it."),
        ]
    )
    sandbox = DrawSandbox(
        {_xml("label"): "label"},
        layout=(FIXTURES / "graphviz.json").read_bytes(),
    )
    sandbox.drawings[
        drawio_from_layout(SPEC, (FIXTURES / "graphviz.json").read_bytes())
    ] = "graphviz-drawn"

    answer = await _draw(_tool(diagrammer, sandbox, tmp_path, max_renders=3))

    assert sandbox.drawn == ["label", "label", "label", "graphviz-drawn"]
    assert answer == (
        f"Drew {PATH}. Embed it in the note where it belongs as"
        " ![[k8s/ingress.drawio.svg]].\n\nNo drawing of the diagrammer's passed the checks,"
        " so Graphviz laid it out."
    )
    assert (tmp_path / "k8s" / "ingress.drawio.svg").is_file()


async def test_a_drawing_no_fallback_draws_becomes_a_mermaid_block_and_no_file(
    tmp_path: Path,
):
    diagrammer = ScriptedChatModel(
        replies=[_call("render_diagram", "r", xml="<broken")]
    )

    answer = await _draw(_tool(diagrammer, DrawSandbox({}), tmp_path))

    assert answer.startswith(
        f"No drawing passed the checks, so {PATH} was not saved. Put this Mermaid"
        " diagram in the note instead, and no embed of it:\n\n```mermaid\nflowchart LR\n"
    )
    assert not (tmp_path / "k8s").exists()


async def test_the_diagrammer_asks_at_most_max_questions_then_draws_its_best_reading(
    tmp_path: Path,
):
    asking = _call(
        "ask_about_spec",
        "q",
        item="routes",
        question="Does the ingress route to the service or to its pods?",
        options=["the service", "the pods"],
    )
    diagrammer = ScriptedChatModel(replies=[asking])
    tool = _tool(
        diagrammer, DrawSandbox({_xml("good"): "good"}), tmp_path, max_questions=1
    )

    asked = await _draw(tool)
    diagrammer.replies[:] = [
        _call("render_diagram", "r", xml=_xml("good")),
        AIMessage("I guessed that it routes to the service."),
    ]
    diagrammer.requests.clear()
    drawn = await _draw(tool)

    assert asked == (
        f"The diagrammer asks before drawing {PATH}. About routes: Does the ingress route"
        " to the service or to its pods? Options: the service; the pods. Answer by"
        " changing the spec and calling draw_diagram again with the whole spec."
    )
    assert "ask_about_spec" in diagrammer.offered_tools[0]
    assert "ask_about_spec" not in diagrammer.offered_tools[-1]
    assert drawn.endswith("I guessed that it routes to the service.")


async def test_a_changed_spec_lists_the_note_s_sentences_citing_the_changed_items(
    tmp_path: Path,
):
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s" / "ingress.md").write_text(
        "# Ingress\n\nThe ingress routes requests to a service [src_7f3a9c2e81b4:3]."
        " Pods run the app [src_7f3a9c2e81b4:9].\n\n![[k8s/ingress.drawio.svg]]\n"
    )
    diagrammer = ScriptedChatModel(
        replies=[_call("render_diagram", "r", xml=_xml("good")), AIMessage("")]
    )
    tool = _tool(diagrammer, DrawSandbox({_xml("good"): "good"}), tmp_path)
    await _draw(tool)
    changed = DiagramSpec.model_validate(
        {
            **SPEC.model_dump(),
            "arrows": [
                SPEC.arrows[0].model_dump(),
                {**SPEC.arrows[1].model_dump(), "label": "HTTP"},
            ],
        }
    )

    answer = await _draw(tool, changed)

    assert answer.endswith(
        "These sentences cite items the spec changed. Rewrite only them, to match the"
        " new spec:\n- /wiki/k8s/ingress.md: The ingress routes requests to a service"
        " [src_7f3a9c2e81b4:3]."
    )


async def test_a_failed_redraw_leaves_no_drawing_of_the_old_spec(tmp_path: Path):
    (tmp_path / "k8s").mkdir()
    note = "# Ingress\n\n![[k8s/ingress.drawio.svg]]\n"
    (tmp_path / "k8s" / "ingress.md").write_text(note)
    diagrammer = ScriptedChatModel(
        replies=[_call("render_diagram", "r", xml=_xml("good")), AIMessage("")]
    )
    tool = _tool(diagrammer, DrawSandbox({_xml("good"): "good"}), tmp_path)
    await _draw(tool)
    diagrammer.replies[:] = [_call("render_diagram", "r", xml="<broken")]
    diagrammer.requests.clear()
    changed = DiagramSpec.model_validate({**SPEC.model_dump(), "title": "Routing"})

    answer = await _draw(tool, changed)

    assert answer.startswith(f"No drawing passed the checks, so {PATH} was not saved.")
    assert not (tmp_path / "k8s" / "ingress.drawio.svg").exists()
    [failure] = links_work(tmp_path, {"k8s/ingress.md": ""}, ())["k8s/ingress.md"]
    assert failure.startswith(
        "it links to pages that don't exist: [[k8s/ingress.drawio.svg]]."
    )


@pytest.mark.parametrize(
    "path",
    [
        "/wiki/../x.drawio.svg",
        "/wiki/.obsidian/x.drawio.svg",
        "/wiki/Sources/x.drawio.svg",
        "/wiki/x.svg",
        "/x.drawio.svg",
    ],
)
async def test_a_path_outside_the_wiki_s_own_drawings_is_refused(
    tmp_path: Path, path: str
):
    tool = _tool(ScriptedChatModel(replies=[]), DrawSandbox({}), tmp_path)

    answer = await tool.ainvoke({"path": path, "spec": SPEC.model_dump()})

    assert answer.startswith("path must be a .drawio.svg file in /wiki/")


async def test_a_drawing_never_overwrites_a_file_the_run_did_not_draw(tmp_path: Path):
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s" / "ingress.drawio.svg").write_text("the user's")
    tool = _tool(ScriptedChatModel(replies=[]), DrawSandbox({}), tmp_path)

    answer = await _draw(tool)

    assert answer == f"{PATH} already exists. Draw to a new file."
    assert (tmp_path / "k8s" / "ingress.drawio.svg").read_text() == "the user's"
