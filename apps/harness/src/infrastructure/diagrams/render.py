import base64
import binascii
from functools import cache
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from src.clients.sandbox_templates import DRAWIO, PLAYWRIGHT_BROWSERS
from src.core.config import DiagramSettings
from src.infrastructure.diagrams.errors import DiagramUnrenderable
from src.infrastructure.diagrams.schemas import Rendered
from src.infrastructure.sources import Sandbox


@cache
def _script(name: str) -> bytes:
    """A script from the app's sandbox folder, which runs inside the sandbox"""
    return (Path(__file__).parents[3] / "sandbox" / name).read_bytes()


async def _in_sandbox(
    sandbox: Sandbox,
    files: dict[str, bytes],
    command: str,
    output: str,
    settings: DiagramSettings,
) -> bytes:
    """Uploads files to a folder of their own in the sandbox, runs command there and
    returns the output file it wrote; raises DiagramUnrenderable when it fails or the
    file is bigger than settings.max_bytes"""
    backend = await sandbox()
    folder = f"/tmp/zumi-diagrams/{uuid4().hex}"
    uploaded = await backend.aupload_files(
        [(f"{folder}/{name}", content) for name, content in files.items()]
    )
    if any(upload.error for upload in uploaded):
        raise DiagramUnrenderable("The sandbox could not take the diagram")
    ran = await backend.aexecute(
        f"cd {folder} && ({command}) > /dev/null 2>&1 && test -f {output}"
        f" && head -c {settings.max_bytes + 1} {output} | base64",
        timeout=settings.render_timeout_s,
    )
    if ran.exit_code != 0:
        raise DiagramUnrenderable("The sandbox could not draw the diagram")
    try:
        content = base64.b64decode(ran.output)
    except binascii.Error as error:
        raise DiagramUnrenderable("The sandbox's drawing could not be read") from error
    if len(content) > settings.max_bytes:
        raise DiagramUnrenderable(
            f"The drawing is bigger than {settings.max_bytes} bytes"
        )
    return content


async def render_drawio(
    sandbox: Sandbox, xml: str, settings: DiagramSettings
) -> Rendered:
    """xml drawn by draw.io's web app in the sandbox's headless Chromium, with where
    each box, arrow and label landed and the shapes draw.io's library lacks"""
    try:
        return Rendered.model_validate_json(
            await _in_sandbox(
                sandbox,
                {
                    "diagram.xml": xml.encode(),
                    "drawio_render.py": _script("drawio_render.py"),
                    "drawio_measure.js": _script("drawio_measure.js"),
                },
                f"PLAYWRIGHT_BROWSERS_PATH={PLAYWRIGHT_BROWSERS} python3"
                f" drawio_render.py {DRAWIO} diagram.xml rendered.json",
                "rendered.json",
                settings,
            )
        )
    except ValidationError as error:
        raise DiagramUnrenderable("The drawing could not be read") from error


async def graphviz_layout(
    sandbox: Sandbox, dot: str, settings: DiagramSettings
) -> bytes:
    """Graphviz's dot layout of the dot graph, as its JSON output"""
    return await _in_sandbox(
        sandbox,
        {"diagram.dot": dot.encode()},
        "dot -Tjson0 diagram.dot -o layout.json",
        "layout.json",
        settings,
    )
