import asyncio
import codecs
import inspect
import os
import shutil
import signal
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from e2b import (
    CommandExitException,
    CommandResult,
    FileNotFoundException,
    FileType,
    TimeoutException,
)


@dataclass
class LocalSandbox:
    sandbox_id: str
    created_with: dict[str, object]
    exec_prefix: tuple[str, ...]
    ran: list[str] = field(default_factory=list)
    written: set[Path] = field(default_factory=set)
    processes: list[asyncio.subprocess.Process] = field(default_factory=list)
    killed: bool = False

    def __post_init__(self) -> None:
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(
            get_info=self._get_info, write=self._write, read=self._read
        )

    async def _run(
        self,
        cmd: str,
        cwd: str | None = None,
        on_stdout: Callable[[str], object] | None = None,
        on_stderr: Callable[[str], object] | None = None,
        timeout: float | None = 60,
        retain_output: bool = True,
    ) -> CommandResult:
        """Runs cmd as E2B's commands.run does, in a shell after exec_prefix: it hands
        each chunk of output to on_stdout or on_stderr as it arrives, keeps it only
        with retain_output, stops at timeout unless it is 0 and raises
        CommandExitException when cmd exits non-zero"""
        self.ran.append(cmd)
        process = await asyncio.create_subprocess_exec(
            *self.exec_prefix,
            "sh",
            "-c",
            cmd,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self.processes.append(process)
        kept: dict[str, list[str]] = {"stdout": [], "stderr": []}

        async def read(
            stream: asyncio.StreamReader | None,
            handler: Callable[[str], object] | None,
            chunks: list[str],
        ) -> None:
            assert stream is not None
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while chunk := await stream.read(65536):
                text = decoder.decode(chunk)
                if not text:
                    continue
                if retain_output:
                    chunks.append(text)
                if handler is not None and inspect.isawaitable(
                    handled := handler(text)
                ):
                    await handled

        try:
            async with asyncio.timeout(timeout or None):
                await asyncio.gather(
                    read(process.stdout, on_stdout, kept["stdout"]),
                    read(process.stderr, on_stderr, kept["stderr"]),
                )
                await process.wait()
        except TimeoutError:
            raise TimeoutException("deadline_exceeded") from None
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = (
            ("".join(kept["stdout"]), "".join(kept["stderr"]))
            if retain_output
            else (None, None)
        )
        if process.returncode != 0:
            raise CommandExitException(
                stdout=stdout, stderr=stderr, exit_code=process.returncode, error=None
            )
        return CommandResult(stdout=stdout, stderr=stderr, exit_code=0, error=None)

    async def _get_info(self, path: str) -> SimpleNamespace:
        if not Path(path).exists():
            raise FileNotFoundException(path)
        return SimpleNamespace(
            type=FileType.DIR if Path(path).is_dir() else FileType.FILE
        )

    async def _write(self, path: str, content: bytes) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(content)
        self.written.add(Path(path).parent)

    async def _read(self, path: str, format: str = "text") -> bytes | str:
        content = Path(path).read_bytes()
        return content if format == "bytes" else content.decode()

    async def kill(self) -> None:
        """Stops every process the sandbox started and removes what it wrote"""
        for process in self.processes:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        for folder in self.written:
            shutil.rmtree(folder, ignore_errors=True)
        self.killed = True


@dataclass
class LocalE2B:
    exec_prefix: tuple[str, ...] = ()
    sandboxes: list[LocalSandbox] = field(default_factory=list)

    async def create(self, **kwargs: object) -> LocalSandbox:
        """Starts a sandbox as AsyncSandbox.create does, whose commands run on this
        machine after exec_prefix, such as docker exec <container>"""
        sandbox = LocalSandbox(f"local-{len(self.sandboxes)}", kwargs, self.exec_prefix)
        self.sandboxes.append(sandbox)
        return sandbox
