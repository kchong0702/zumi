class PlansRefused(Exception):
    def __init__(self, refusals: int) -> None:
        """Says how many proposed plans were sent back before the last one failed its
        checks too"""
        super().__init__(
            f"The research plans kept failing their checks: {refusals} were sent back "
            "and the next failed too, so no research was done."
        )
