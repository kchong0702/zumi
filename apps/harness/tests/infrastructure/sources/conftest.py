import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import override

from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox


class DockerSandbox(BaseSandbox):
    def __init__(self, container: str) -> None:
        """Stands in for an E2B sandbox with a running Docker container"""
        self._container = container

    @property
    @override
    def id(self) -> str:
        return self._container

    @override
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        ran = subprocess.run(
            ["docker", "exec", self._container, "sh", "-c", command],
            check=False,
            capture_output=True,
            timeout=timeout,
        )
        return ExecuteResponse(
            output=(ran.stdout + ran.stderr).decode(errors="replace"),
            exit_code=ran.returncode,
        )

    @override
    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        for path, content in files:
            subprocess.run(
                [
                    "docker",
                    "exec",
                    "-i",
                    self._container,
                    "sh",
                    "-c",
                    f"mkdir -p {Path(path).parent} && cat > {path}",
                ],
                input=content,
                check=True,
            )
        return [FileUploadResponse(path=path) for path, _ in files]

    @override
    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        found = []
        for path in paths:
            ran = subprocess.run(
                ["docker", "exec", self._container, "cat", path],
                check=False,
                capture_output=True,
            )
            found.append(
                FileDownloadResponse(path=path, content=ran.stdout)
                if ran.returncode == 0
                else FileDownloadResponse(path=path, error="file_not_found")
            )
        return found


class FakeSandbox(BaseSandbox):
    def __init__(self, outputs: dict[str, bytes]) -> None:
        """A sandbox whose commands write outputs, by file name"""
        self.outputs = outputs
        self.commands: list[str] = []
        self.uploaded: dict[str, bytes] = {}
        self.downloaded: list[str] = []

    @property
    @override
    def id(self) -> str:
        return "fake"

    @override
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        self.commands.append(command)
        if command.startswith("wc -c < "):
            size = len(self.outputs[Path(command.split()[-1]).name])
            return ExecuteResponse(output=f"{size}\n", exit_code=0)
        return ExecuteResponse(output="", exit_code=0)

    @override
    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        self.uploaded.update(files)
        return [FileUploadResponse(path=path) for path, _ in files]

    @override
    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        self.downloaded.extend(paths)
        return [
            FileDownloadResponse(path=path, content=self.outputs[Path(path).name])
            for path in paths
        ]


def started(sandbox: BaseSandbox) -> Callable[[], Awaitable[BaseSandbox]]:
    """sandbox as a run's lazily started sandbox"""

    async def start() -> BaseSandbox:
        return sandbox

    return start
