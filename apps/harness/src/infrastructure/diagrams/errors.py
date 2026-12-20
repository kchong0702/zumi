class DiagramUnrenderable(Exception):
    def __init__(self, reason: str) -> None:
        """Says why the sandbox could not draw or lay out a diagram"""
        super().__init__(reason)
