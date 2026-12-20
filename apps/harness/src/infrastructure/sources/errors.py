class SourceUnreadable(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words the agent reads, why a source could not be read"""
        super().__init__(reason)
