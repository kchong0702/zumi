import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
from functools import cache
from pathlib import Path
from uuid import uuid4

from deepagents.backends.protocol import SandboxBackendProtocol
from pydantic import BaseModel, ConfigDict, ValidationError

from src.core.config import MathsSettings, VisualsSettings
from src.infrastructure.maths import MathJaxTimedOut, mathjax_errors
from src.infrastructure.visuals.errors import VisualFailed
from src.infrastructure.visuals.frames import frame_failures
from src.infrastructure.visuals.schemas import MathsObject, ScenePlan, SceneRun

Sandbox = Callable[[], Awaitable[SandboxBackendProtocol]]
"""The run's visuals sandbox, started on first use"""


class _Drawn(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    error: str
    """Why the plot's code failed, empty when it drew the plot"""


@cache
def _sandbox_file(name: str) -> bytes:
    """A file of the harness's sandbox folder"""
    return (Path(__file__).parents[3] / "sandbox" / name).read_bytes()


async def _take(
    backend: SandboxBackendProtocol, path: str, timeout: int, max_bytes: int
) -> bytes:
    """The file at path in the sandbox, reading at most max_bytes + 1 bytes of it;
    raises VisualFailed when it is missing or bigger than max_bytes"""
    taken = await backend.aexecute(
        f"test -f {path} && head -c {max_bytes + 1} {path} | base64", timeout=timeout
    )
    if taken.exit_code != 0:
        raise VisualFailed("The sandbox drew nothing")
    try:
        content = base64.b64decode(taken.output)
    except binascii.Error as error:
        raise VisualFailed("The sandbox's drawing could not be read") from error
    if len(content) > max_bytes:
        raise VisualFailed(f"The drawing is bigger than {max_bytes} bytes")
    return content


async def _run(
    sandbox: Sandbox,
    files: dict[str, bytes],
    command: str,
    settings: VisualsSettings,
) -> tuple[SandboxBackendProtocol, str]:
    """Uploads files with the style file to a folder of their own in the sandbox and
    runs command there, what it prints thrown away; returns the sandbox and the
    folder"""
    backend = await sandbox()
    folder = f"/tmp/zumi-visuals/{uuid4().hex}"
    uploaded = await backend.aupload_files(
        [
            (f"{folder}/{name}", content)
            for name, content in {
                **files,
                "visuals_style.toml": _sandbox_file("visuals_style.toml"),
            }.items()
        ]
    )
    if any(upload.error for upload in uploaded):
        raise VisualFailed("The sandbox could not take the files to draw")
    ran = await backend.aexecute(
        f"cd {folder} && ({command}) > /dev/null 2>&1",
        timeout=settings.render_timeout_s,
    )
    if ran.exit_code != 0:
        raise VisualFailed(
            f"The sandbox failed or took longer than {settings.render_timeout_s} s "
            "to draw it"
        )
    return backend, folder


async def render_plot(
    sandbox: Sandbox, code: str, suffix: str, settings: VisualsSettings
) -> bytes:
    """The plot that matplotlib code draws in the sandbox, as a still image or, for a
    .gif, an animation"""
    backend, folder = await _run(
        sandbox,
        {
            "plot.py": code.encode(),
            "matplotlib_plot.py": _sandbox_file("matplotlib_plot.py"),
        },
        f"python3 matplotlib_plot.py plot.py plot{suffix}",
        settings,
    )
    try:
        drawn = _Drawn.model_validate_json(
            await _take(
                backend,
                f"{folder}/result.json",
                settings.render_timeout_s,
                settings.max_bytes,
            )
        )
    except ValidationError as error:
        raise VisualFailed("The sandbox's answer could not be read") from error
    if drawn.error:
        raise VisualFailed(f"The plot's code failed: {drawn.error}")
    return await _take(
        backend, f"{folder}/plot{suffix}", settings.render_timeout_s, settings.max_bytes
    )


async def render_scene(
    sandbox: Sandbox,
    plan: ScenePlan,
    suffix: str,
    settings: VisualsSettings,
    maths: MathsSettings,
) -> bytes:
    """The scene plan drawn by Manim in the sandbox as a .gif or .mp4, once MathJax
    renders its maths objects' LaTeX and every frame passes frame_failures"""
    seconds = sum(step.seconds for step in plan.steps)
    if seconds > settings.max_scene_s:
        raise VisualFailed(
            f"The scene lasts {seconds:g} s, longer than {settings.max_scene_s:g} s"
        )
    labels = [thing for thing in plan.objects if isinstance(thing, MathsObject)]
    if len(labels) > maths.max_per_page:
        raise VisualFailed(
            f"The scene has {len(labels)} maths objects, more than {maths.max_per_page}"
        )
    if long := [thing.id for thing in labels if len(thing.latex) > maths.max_chars]:
        raise VisualFailed(
            f"The LaTeX of {', '.join(long)} is longer than {maths.max_chars} "
            "characters"
        )
    try:
        errors = await asyncio.to_thread(
            mathjax_errors,
            [(thing.latex, True) for thing in labels],
            maths.timeout_s,
        )
    except MathJaxTimedOut as error:
        raise VisualFailed(
            f"{error} to render the scene's maths; use fewer or shorter equations"
        ) from error
    if failures := [
        f"- {thing.id}: MathJax can't render {thing.latex}: {error}"
        for thing, error in zip(labels, errors, strict=True)
        if error is not None
    ]:
        raise VisualFailed("The scene's maths fails its check:\n" + "\n".join(failures))
    backend, folder = await _run(
        sandbox,
        {
            "plan.json": plan.model_dump_json().encode(),
            "manim_scene.py": _sandbox_file("manim_scene.py"),
        },
        f"python3 manim_scene.py plan.json {suffix.removeprefix('.')}",
        settings,
    )
    try:
        run = SceneRun.model_validate_json(
            await _take(
                backend,
                f"{folder}/result.json",
                settings.render_timeout_s,
                settings.max_bytes,
            )
        )
    except ValidationError as error:
        raise VisualFailed("The sandbox's answer could not be read") from error
    if run.error:
        raise VisualFailed(run.error)
    if any(frame.step >= len(plan.steps) for frame in run.frames):
        raise VisualFailed("The sandbox's answer could not be read")
    if failures := frame_failures(plan, run):
        raise VisualFailed(
            "The scene fails its checks; change the plan so that no label overlaps "
            "another label or a solid shape and nothing leaves the frame in any "
            "frame:\n" + "\n".join(f"- {failure}" for failure in failures)
        )
    return await _take(
        backend,
        f"{folder}/scene{suffix}",
        settings.render_timeout_s,
        settings.max_bytes,
    )
