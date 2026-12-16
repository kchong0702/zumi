import base64
from dataclasses import dataclass, field
from pathlib import Path

from deepagents.backends.protocol import ExecuteResponse, FileUploadResponse

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class SandboxStandIn:
    output: bytes
    """The file the command writes, which the stand-in hands back"""

    exit_code: int = 0
    """How the command exits"""

    uploaded: dict[str, bytes] = field(default_factory=dict)
    """Each file uploaded, by its name"""

    commands: list[str] = field(default_factory=list)
    """Each command run"""

    async def aupload_files(
        self, files: list[tuple[str, bytes]]
    ) -> list[FileUploadResponse]:
        """Keeps each file by its name"""
        self.uploaded.update({Path(path).name: content for path, content in files})
        return [FileUploadResponse(path=path) for path, _ in files]

    async def aexecute(
        self, command: str, timeout: int | None = None
    ) -> ExecuteResponse:
        """Answers with the output file in base64, as the sandbox's command prints it"""
        self.commands.append(command)
        return ExecuteResponse(
            output=base64.b64encode(self.output).decode(), exit_code=self.exit_code
        )
