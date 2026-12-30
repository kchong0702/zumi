class UnreadableTarget(Exception):
    def __init__(self, reason: str) -> None:
        """Says why what an action changes, deletes or sends can't be shown"""
        super().__init__(reason)
