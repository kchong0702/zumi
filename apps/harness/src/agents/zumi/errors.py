class ResearchAgentFailed(Exception):
    def __init__(self) -> None:
        """Says a research mode turn's research call failed, in a run that no longer
        holds its error"""
        super().__init__("The research agent failed")
