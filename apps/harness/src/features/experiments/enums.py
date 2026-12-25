from enum import StrEnum


class ExperimentAuthor(StrEnum):
    research_agent = "research_agent"
    """The research agent, through its experiment tools"""

    user = "user"
    """The user, by editing an experiment's code or running it from the editor"""


class Comparison(StrEnum):
    above = ">"
    """The metric is above the threshold"""

    at_least = ">="
    """The metric is at least the threshold"""

    below = "<"
    """The metric is below the threshold"""

    at_most = "<="
    """The metric is at most the threshold"""


class Verdict(StrEnum):
    supported = "supported"
    """The run logged the metric, and it meets the prediction"""

    refuted = "refuted"
    """The run logged the metric, and it misses the prediction"""

    failed = "failed"
    """The run exited with an error or logged no number for the metric"""
