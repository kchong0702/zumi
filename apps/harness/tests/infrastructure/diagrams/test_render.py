import pytest

from src.core.config import DiagramSettings
from src.infrastructure.diagrams.errors import DiagramUnrenderable
from src.infrastructure.diagrams.render import graphviz_layout, render_drawio
from tests.infrastructure.diagrams.conftest import FIXTURES, SandboxStandIn


async def test_a_drawing_comes_back_with_where_each_cell_landed():
    sandbox = SandboxStandIn((FIXTURES / "good.json").read_bytes())

    async def started() -> SandboxStandIn:
        return sandbox

    rendered = await render_drawio(started, "<mxGraphModel/>", DiagramSettings())

    assert rendered.error is None
    assert [box.id for box in rendered.boxes] == ["user", "ingress", "service"]
    assert rendered.svg.startswith("<svg") and "content=" in rendered.svg
    assert sandbox.uploaded["diagram.xml"] == b"<mxGraphModel/>"
    assert {"drawio_render.py", "drawio_measure.js"} <= sandbox.uploaded.keys()


@pytest.mark.parametrize(
    ("output", "exit_code"),
    [(b"", 1), (b"not json", 0), (b"x" * 11, 0)],
)
async def test_a_sandbox_that_fails_to_draw_raises(output: bytes, exit_code: int):
    async def started() -> SandboxStandIn:
        return SandboxStandIn(output, exit_code)

    with pytest.raises(DiagramUnrenderable):
        await render_drawio(started, "<mxGraphModel/>", DiagramSettings(max_bytes=10))


async def test_graphviz_lays_out_the_dot_graph_in_the_sandbox():
    sandbox = SandboxStandIn(b'{"bb": "0,0,1,1"}')

    async def started() -> SandboxStandIn:
        return sandbox

    layout = await graphviz_layout(started, "digraph {}", DiagramSettings())

    assert layout == b'{"bb": "0,0,1,1"}'
    assert sandbox.uploaded == {"diagram.dot": b"digraph {}"}
