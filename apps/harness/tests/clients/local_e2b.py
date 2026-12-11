import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from e2b import FileNotFoundException, FileType, TimeoutException


@dataclass
class LocalSandbox:
    sandbox_id: str
    created_with: dict[str, object]
    exec_prefix: tuple[str, ...]
    ran: list[str] = field(default_factory=list)
    written: set[Path] = field(default_factory=set)
    killed: bool = False

    def __post_init__(self) -> None:
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(
            get_info=self._get_info, write=self._write, read=self._read
        )

    async def _run(self, command: str, cwd: str, timeout: int) -> SimpleNamespace:
        """Runs command as E2B's commands.run would, in a shell after exec_prefix"""
        self.ran.append(command)
        process = await asyncio.create_subprocess_exec(
            *self.exec_prefix,
            "sh",
            "-c",
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError:
            process.kill()
            raise TimeoutException("deadline_exceeded") from None
        return SimpleNamespace(
            stdout=stdout.decode(), stderr=stderr.decode(), exit_code=process.returncode
        )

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
