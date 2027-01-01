from dataclasses import replace
from typing import override

from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import GrepResult, ReadResult
from z0_guardrail import AGENT_TRUST, Origin

from src.clients.errors import WikiAccessUnavailable
from src.core.config import WikiSettings
from src.infrastructure.sources import CITATION, SOURCES
from src.infrastructure.wiki import (
    Access,
    Checkout,
    MediaNotImage,
    MediaTooLarge,
    WikiFailed,
    fetch_media,
    user_lines,
)


def _ranges(numbers: list[int]) -> str:
    """numbers, in order, with each run of consecutive ones written first-last"""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and runs[-1][-1] == number - 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    return ", ".join(
        str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}" for run in runs
    )


class WikiFilesystemBackend(FilesystemBackend):
    def __init__(
        self, checkout: Checkout, settings: WikiSettings, access: Access
    ) -> None:
        """The checkout's files, with their text marked untrusted, the lines the user
        wrote listed after a page and Git LFS images downloaded before they're read"""
        super().__init__(root_dir=checkout.path, virtual_mode=True)
        self._checkout = checkout
        """The run's checkout of the user's wiki"""

        self._settings = settings
        """The wiki's settings"""

        self._access = access
        """Gets the run's token for the user's wiki"""

    @override
    async def aread(
        self, file_path: str, offset: int = 0, limit: int = 2000
    ) -> ReadResult:
        """file_path's text inside <read_file untrusted>, followed outside a source
        snapshot by which of its lines the user wrote and which of those cite no
        source; a Git LFS file that isn't an image or can't be downloaded fails with
        why"""
        page = file_path.lstrip("/")
        try:
            await fetch_media(self._checkout, self._settings, self._access, page)
        except (
            MediaNotImage,
            MediaTooLarge,
            WikiFailed,
            WikiAccessUnavailable,
        ) as error:
            return ReadResult(error=str(error))
        read = await super().aread(file_path, offset, limit)
        if read.file_data is None or read.file_data.get("encoding") == "base64":
            return read
        content = AGENT_TRUST.wrap_untrusted(
            "read_file", read.file_data["content"], Origin.OUTSIDE
        )
        wrote = (
            []
            if page.split("/")[0] == SOURCES
            else await user_lines(self._settings, self._checkout.path, page)
        )
        if wrote:
            uncited = [number for number, line in wrote if not CITATION.search(line)]
            content += (
                f"\n\nLines the user wrote: {_ranges([number for number, _ in wrote])}. "
                "Only add new blocks to this page."
            )
            if uncited:
                content += (
                    "\nFrom you, the user's own notes, citing no source: "
                    f"{_ranges(uncited)}."
                )
        return replace(read, file_data={**read.file_data, "content": content})

    @override
    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:
        """The lines matching pattern, each inside <grep untrusted>"""
        found = await super().agrep(
            pattern, path, glob, max_count=max_count, context_lines=context_lines
        )
        return replace(
            found,
            matches=None
            if found.matches is None
            else [
                {
                    **match,
                    "text": AGENT_TRUST.wrap_untrusted(
                        "grep", match["text"], Origin.OUTSIDE
                    ),
                }
                for match in found.matches
            ],
        )
