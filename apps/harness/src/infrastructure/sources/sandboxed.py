import asyncio
import base64
import binascii
import shlex
from collections.abc import Awaitable, Callable
from functools import cache
from importlib.metadata import version
from pathlib import Path
from typing import Literal
from uuid import uuid4

from deepagents.backends.protocol import SandboxBackendProtocol
from pydantic import BaseModel, ConfigDict, ValidationError

from src.core.config import SourcesSettings
from src.infrastructure.persistence import SourceKind
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.lines import file_lines, flat, sentences
from src.infrastructure.sources.types import Extracted

Sandbox = Callable[[], Awaitable[SandboxBackendProtocol]]
"""The run's extraction sandbox, started on first use"""


class _Block(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    kind: Literal["text", "table", "formula", "code"]
    """What Docling read the block as"""

    text: str = ""
    """The block's text, LaTeX for a formula Docling read"""

    rows: tuple[tuple[str, ...], ...] = ()
    """A table's cells, row by row"""


class _Read(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    extractor: str
    """Docling and its version"""

    pages: int
    """How many pages the PDF has"""

    blocks: tuple[_Block, ...]
    """The PDF's text, tables, formulas and code in reading order"""


@cache
def _docling_script() -> bytes:
    """The script that reads a PDF with Docling inside the sandbox"""
    return (Path(__file__).parents[3] / "sandbox" / "docling_blocks.py").read_bytes()


async def _in_sandbox(
    sandbox: Sandbox,
    files: dict[str, bytes],
    command: str,
    output: str,
    timeout: int,
    max_bytes: int,
) -> bytes:
    """Uploads files to a folder of their own in the sandbox, runs command there with
    what it prints thrown away and returns the output file it wrote, reading at most
    max_bytes + 1 bytes of it; raises SourceUnreadable when it fails or the file is
    bigger than max_bytes"""
    backend = await sandbox()
    folder = f"/tmp/zumi-sources/{uuid4().hex}"
    uploaded = await backend.aupload_files(
        [(f"{folder}/{name}", content) for name, content in files.items()]
    )
    if any(upload.error for upload in uploaded):
        raise SourceUnreadable("The sandbox could not take the source")
    ran = await backend.aexecute(
        f"mkdir -p {folder} && cd {folder} && ({command}) > /dev/null 2>&1",
        timeout=timeout,
    )
    if ran.exit_code != 0:
        raise SourceUnreadable("The sandbox could not read the source")
    taken = await backend.aexecute(
        f"test -f {folder}/{output} && head -c {max_bytes + 1} {folder}/{output} "
        "2> /dev/null | base64",
        timeout=timeout,
    )
    if taken.exit_code != 0:
        raise SourceUnreadable("The sandbox could not read the source")
    try:
        content = base64.b64decode(taken.output)
    except binascii.Error as error:
        raise SourceUnreadable("The sandbox could not read the source") from error
    if len(content) > max_bytes:
        raise SourceUnreadable(
            f"The sandbox's reading of the source is bigger than {max_bytes} bytes"
        )
    return content


def _block_lines(read: _Read, formulas: bool, split_chars: int) -> Extracted:
    """Docling's blocks split into sentences, table rows, code lines and formulas,
    marking the formulas its model read when formulas is set and splitting at most
    split_chars characters into sentences at once"""
    lines: list[str] = []
    machine_read: list[int] = []
    for block in read.blocks:
        match block.kind:
            case "table":
                lines.extend(
                    row
                    for row in (
                        " | ".join(flat(cell) for cell in row) for row in block.rows
                    )
                    if row.strip(" |")
                )
            case "code":
                lines.extend(file_lines(block.text))
            case "formula" if flat(block.text):
                lines.append(f"$${flat(block.text)}$$")
                if formulas:
                    machine_read.append(len(lines))
            case _:
                lines.extend(sentences(block.text, split_chars))
    return Extracted(
        kind=SourceKind.pdf,
        lines=tuple(lines),
        extractor=f"{read.extractor}, pysbd {version('pysbd')}, split_chars {split_chars}",
        machine_read=tuple(machine_read),
    )


async def pdf_lines(
    sandbox: Sandbox, pdf: bytes, settings: SourcesSettings, max_pages: int | None
) -> Extracted:
    """The text of a PDF read by Docling in the sandbox, its formulas read into LaTeX
    when settings.pdf_formulas is set; raises SourceUnreadable for one with more than
    max_pages pages"""
    try:
        read = _Read.model_validate_json(
            await _in_sandbox(
                sandbox,
                {"source.pdf": pdf, "docling_blocks.py": _docling_script()},
                "python3 docling_blocks.py source.pdf blocks.json "
                + ("formulas" if settings.pdf_formulas else "text")
                + ("" if max_pages is None else f" {max_pages}"),
                "blocks.json",
                settings.pdf_timeout_s,
                settings.max_bytes,
            )
        )
    except ValidationError as error:
        raise SourceUnreadable("Docling's answer could not be read") from error
    if max_pages is not None and read.pages > max_pages:
        raise SourceUnreadable(
            f"The PDF has {read.pages} pages, more than the {max_pages} an uploaded "
            "file may have"
        )
    return await asyncio.to_thread(
        _block_lines, read, settings.pdf_formulas, settings.split_chars
    )


async def rendered_page(sandbox: Sandbox, url: str, settings: SourcesSettings) -> bytes:
    """The HTML of the page at url once the sandbox's headless Chromium ran its
    JavaScript"""
    return await _in_sandbox(
        sandbox,
        {},
        "chromium-headless-shell --no-sandbox --disable-gpu --user-data-dir=profile"
        f" --virtual-time-budget={settings.render_budget_s * 1000}"
        f" --dump-dom {shlex.quote(url)} > page.html",
        "page.html",
        settings.render_timeout_s,
        settings.max_bytes,
    )
