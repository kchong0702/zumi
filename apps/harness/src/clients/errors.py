class RunTokenRefused(Exception):
    def __init__(self, reason: str) -> None:
        """Says, in words an agent reads, why the Zumi API gives the run no run token"""
        super().__init__(reason)
