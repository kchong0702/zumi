class ExperimentUnrunnable(Exception):
    def __init__(self, reason: str) -> None:
        """Says why an experiment's code can't be declared or run"""
        super().__init__(reason)
