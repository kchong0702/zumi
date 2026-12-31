from collections.abc import Mapping, Sequence

from src.infrastructure.wiki.names import escaped


class WikiFailed(Exception):
    def __init__(self, reason: str) -> None:
        """Says why the run's wiki could not be cloned or its edits saved"""
        super().__init__(reason)


class EditsClashed(WikiFailed):
    def __init__(self, pages: Sequence[str]) -> None:
        """Says which pages the run and another edit changed on the same lines"""
        super().__init__(
            "These pages changed in the wiki on the same lines while the run edited "
            f"them: {', '.join(map(escaped, pages))}"
        )
        self.pages = pages
        """The pages that clashed, by their paths from the wiki's root"""


class PagesFailedChecks(Exception):
    def __init__(self, failures: Mapping[str, Sequence[str]]) -> None:
        """Says which checks each failing page failed, escaping the bytes of a page's
        name that aren't UTF-8"""
        super().__init__(
            "\n".join(
                f"{escaped(page)}: {reason}"
                for page, reasons in failures.items()
                for reason in reasons
            )
        )
        self.failures = failures
        """Why each failing page failed, by its path from the wiki's root"""


class MediaTooLarge(Exception):
    def __init__(self, page: str, size: int, limit: int) -> None:
        """Says that the Git LFS image at page is over the limit a run downloads"""
        super().__init__(
            f"{escaped(page)} is {size} bytes, over the {limit}-byte limit on opening "
            "a wiki image kept in Git LFS"
        )


class MediaNotImage(Exception):
    def __init__(self) -> None:
        """Says that a Git LFS file that isn't an image can't be opened"""
        super().__init__(
            "Only images in the wiki can be opened, and this file isn't one"
        )
