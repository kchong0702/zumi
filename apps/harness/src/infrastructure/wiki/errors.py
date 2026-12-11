from collections.abc import Mapping, Sequence


class WikiFailed(Exception):
    def __init__(self, reason: str) -> None:
        """Says why the run's wiki could not be cloned or its edits saved"""
        super().__init__(reason)


class PagesFailedChecks(Exception):
    def __init__(self, failures: Mapping[str, Sequence[str]]) -> None:
        """Says which checks each failing page failed, escaping the bytes of a page's
        name that aren't UTF-8"""
        super().__init__(
            "\n".join(
                page.encode("utf-8", "surrogateescape").decode(
                    "utf-8", "backslashreplace"
                )
                + f": {reason}"
                for page, reasons in failures.items()
                for reason in reasons
            )
        )
        self.failures = failures
        """Why each failing page failed, by its path from the wiki's root"""
