class AnswerUnfinished(Exception):
    def __init__(self) -> None:
        """Says the research agent's answer was still empty or cut off once it had no
        repair left"""
        super().__init__(
            "The research agent's answer was empty or cut off before it ended "
            "normally, such as at its max_tokens, after every repair, so none of it was "
            "shown"
        )
