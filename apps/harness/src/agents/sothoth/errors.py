class AnswerUnfinished(Exception):
    def __init__(self) -> None:
        """Says the research agent's answer was still empty or cut off once it had no
        repair left"""
        super().__init__(
            "The research agent's answer was empty or cut off before it ended "
            "normally, such as at its max_tokens, after every repair, so none of it was "
            "shown"
        )


class PlansRefused(Exception):
    def __init__(self, refusals: int) -> None:
        """Says how many proposed plans were sent back before the last one failed its
        checks too"""
        super().__init__(
            f"The research plans kept failing their checks: {refusals} were sent back "
            "and the next failed too, so no research was done."
        )
