from datetime import datetime

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.features.experiments.enums import Verdict
from src.shared.author.enums import Author


class ExperimentCard(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    name: str
    """The experiment's name, its folder under experiments/ in the user's wiki"""

    claim: str
    """The hypothesis the experiment tests"""

    prediction: str
    """What the metric must be for the claim to hold, such as accuracy >= 0.9"""

    verdict: Verdict
    """Whether the run's metric met the prediction, or the run failed"""

    result: dict[str, str]
    """Each metric the run logged, as the gate renders it"""

    run: str
    """The run's id as a citation names it, such as run_12"""

    error: str | None
    """Why the run failed, none unless the verdict is failed"""

    started_by: Author
    """Who ran it"""

    started_at: datetime
    """When its script started"""

    duration_ms: int
    """How long its script ran"""

    exit_code: int
    """Its script's exit code"""

    code_path: str
    """The experiment's folder in the user's wiki"""

    code_sha256: str
    """The SHA-256 of the code that ran"""
