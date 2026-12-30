class ExperimentUnrunnable(Exception):
    def __init__(self, reason: str) -> None:
        """Says why an experiment's code can't be declared or run"""
        super().__init__(reason)


class ExperimentBlockEdited(Exception):
    def __init__(self, note: str) -> None:
        """Says that the user wrote in an experiment's result in note"""
        super().__init__(f"The user changed this result in {note}, so it stays there")
