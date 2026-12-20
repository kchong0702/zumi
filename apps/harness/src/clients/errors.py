class RunTokenRefused(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words an agent reads, why the Zumi API gives the run no run token"""
        super().__init__(reason)


class RunTokenUnavailable(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words an agent reads, that the run's token could not be fetched"""
        super().__init__(reason)


class SandboxClosed(Exception):
    def __init__(self) -> None:
        """Says that the run's sandbox has stopped and cannot start again"""
        super().__init__("This run's sandbox has stopped and cannot start again")


class WikiAccessUnavailable(Exception):
    def __init__(self, reason: str) -> None:
        """Says that the run got no token for its user's wiki"""
        super().__init__(reason)


class UploadUnreadable(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words an agent reads, why a file the user uploaded could not be read"""
        super().__init__(reason)
