import asyncio
from collections.abc import Collection
from pathlib import Path, PurePosixPath

import structlog
from langchain.agents.middleware import ToolCallRequest
from langchain_core.tools import ToolException


def visual_error(error: Exception, request: ToolCallRequest) -> str:
    """Logs an unexpected draw_plot or animate_maths failure and answers with only its
    type"""
    name = request.tool_call["name"]
    structlog.stdlib.get_logger().warning(f"{name} failed", exc_info=error)
    return f"{name} could not draw: {type(error).__name__}"


def wiki_file(
    root: Path, path: str, suffixes: tuple[str, ...], written: Collection[Path]
) -> Path:
    """The file path names in /wiki/, the checkout at root; refuses a path outside it,
    in sources/ or a hidden folder, through a symlink, without one of suffixes, or of a
    file that exists and isn't one of written, the run's own drawings"""
    relative = PurePosixPath(path.removeprefix("/wiki/"))
    if (
        not path.startswith("/wiki/")
        or relative.is_absolute()
        or not relative.parts
        or relative.parts[0].lower() == "sources"
        or any(part == ".." or part.startswith(".") for part in relative.parts)
    ):
        raise ToolException(
            f"{path} is no file the wiki can take: give a path in /wiki/ outside "
            f"sources/ and hidden folders, such as /wiki/maths/figure{suffixes[0]}"
        )
    if relative.suffix.lower() not in suffixes:
        raise ToolException(f"{path} must end in {' or '.join(suffixes)}")
    file = root / relative
    if file.resolve() != root.resolve() / relative:
        raise ToolException(f"{path} passes through a link, so it can't be written")
    if file.exists() and file not in written:
        raise ToolException(
            f"{path} is already in the wiki and this run didn't draw it, so it can't "
            "be drawn over. Draw to a new file."
        )
    return file


def _write(file: Path, content: bytes) -> None:
    """Writes content to file, making its folders"""
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)


async def save_visual(
    root: Path, file: Path, content: bytes, written: set[Path]
) -> str:
    """Writes content to file in the checkout at root, adding it to written, and says
    how a note embeds it"""
    await asyncio.to_thread(_write, file, content)
    written.add(file)
    relative = file.relative_to(root).as_posix()
    return f"Saved /wiki/{relative}. Embed it in a note with ![[{relative}]]."
