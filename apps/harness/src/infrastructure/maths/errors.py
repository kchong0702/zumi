class MathJaxFailed(Exception):
    def __init__(self, reason: str) -> None:
        """Says why the MathJax check couldn't run"""
        super().__init__(reason)


class MathJaxTimedOut(Exception):
    def __init__(self, timeout_s: float) -> None:
        """Says MathJax took longer than timeout_s seconds and was killed"""
        super().__init__(f"MathJax took longer than {timeout_s:g} s")
