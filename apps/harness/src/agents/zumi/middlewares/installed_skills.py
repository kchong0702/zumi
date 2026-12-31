from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import override

from deepagents.backends import StoreBackend
from deepagents.backends.protocol import (
    FileDownloadResponse,
    FileInfo,
    LsResult,
    ReadResult,
)
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.skills import SkillsMiddleware
from langchain.agents.middleware import AgentMiddleware
from langgraph.store.memory import InMemoryStore

from src.agents.prompt import read_prompt


class HubSkillsBackend(StoreBackend):
    def __init__(
        self,
        digests: Mapping[str, str],
        read: Callable[[Mapping[str, str]], Awaitable[Mapping[str, str]]],
    ) -> None:
        """Lists the skills' files in digests, by path, and downloads each with read
        the first time it is read"""
        super().__init__(store=InMemoryStore(), namespace=lambda _: ("skills",))
        self._digests = digests
        self._read = read
        self._downloaded: set[str] = set()

    async def _download(self, paths: Sequence[str]) -> None:
        """Keeps each of paths that is a skill's file and isn't downloaded yet"""
        missing = {
            path: self._digests[path]
            for path in paths
            if path in self._digests and path not in self._downloaded
        }
        if not missing:
            return

        files = await self._read(missing)
        await self.aupload_files(
            [(path, text.encode()) for path, text in files.items()]
        )
        self._downloaded |= files.keys()

    @override
    async def als(self, path: str) -> LsResult:
        """The skills' files and folders right under path"""
        folder = f"{path.rstrip('/')}/"
        children = {
            file.removeprefix(folder).partition("/")[:2]
            for file in self._digests
            if file.startswith(folder)
        }
        return LsResult(
            entries=[
                FileInfo(path=f"{folder}{name}{slash}", is_dir=bool(slash))
                for name, slash in sorted(children)
            ]
        )

    @override
    async def aread(
        self, file_path: str, offset: int = 0, limit: int = 2000
    ) -> ReadResult:
        """The file's lines from offset, downloading it first"""
        await self._download([file_path])
        return await super().aread(file_path, offset, limit)

    @override
    async def adownload_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        """The files, downloading those not downloaded yet first"""
        await self._download(paths)
        return await super().adownload_files(paths)


def installed_skills(
    digests: Mapping[str, str],
    read: Callable[[Mapping[str, str]], Awaitable[Mapping[str, str]]],
) -> list[AgentMiddleware]:
    """The middleware that tells the agent of the skills whose files are in digests,
    by path, and lets it read those files, downloaded with read, and nothing else;
    none without files"""
    if not digests:
        return []
    backend = HubSkillsBackend(digests, read)
    return [
        FilesystemMiddleware(
            backend=backend,
            tools=["read_file"],
            tool_token_limit_before_evict=None,
            human_message_token_limit_before_evict=None,
        ),
        SkillsMiddleware(
            backend=backend,
            sources=[("/", "Installed")],
            system_prompt=read_prompt(
                Path(__file__).parents[1] / "prompts/middlewares/installed_skills.md"
            ),
        ),
    ]
