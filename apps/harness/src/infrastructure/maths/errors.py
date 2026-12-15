class MathJaxFailed(Exception):
    def __init__(self, reason: str) -> None:
        """Says why the MathJax check couldn't run"""
        super().__init__(reason)
