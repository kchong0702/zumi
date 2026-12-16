class VisualFailed(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words the agent reads, why a plot or scene could not be drawn"""
        super().__init__(reason)
