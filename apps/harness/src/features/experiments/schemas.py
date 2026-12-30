from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.features.experiments.enums import Comparison, Verdict
from src.shared.author.enums import Author


class ExperimentRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The experiment's id, which run_experiment takes"""

    user_id: UUID
    """The user whose experiment it is"""

    name: str
    """The experiment's name, its folder under experiments/ in the user's wiki"""

    hypothesis: str
    """The claim the experiment tests, in plain words"""

    metric_name: str
    """The metric in metrics.json that decides the verdict"""

    operator: Comparison
    """How the metric must compare with threshold for the hypothesis to hold"""

    threshold: float
    """The number the metric is compared with"""

    script_path: str
    """The Python file in files that runs the experiment and writes metrics.json"""

    files: dict[str, str]
    """The experiment's code, by path from its folder"""

    code_sha256: str
    """The SHA-256 of script_path and files, so changed code is a new experiment"""

    author: Author
    """Who wrote it: the research agent, or the user by running edited code"""

    run_id: UUID | None
    """The research agent's run that declared it, the only run that may run it, none
    for the user's"""

    created_at: datetime
    """When it was created"""


class ExperimentRunRead(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    id: int
    """The run's id, cited as run_<id>"""

    experiment_id: int
    """The experiment whose code ran"""

    experiment: ExperimentRead
    """The experiment whose code ran"""

    started_by: Author
    """Who ran it"""

    started_at: datetime
    """When its script started"""

    finished_at: datetime
    """When its script ended"""

    exit_code: int
    """The script's exit code"""

    output: str
    """What the script printed, stdout and stderr together, its last characters when
    it printed more than the log keeps"""

    metrics: dict[str, float]
    """The numbers the script wrote to metrics.json, empty when it wrote none it could
    log"""

    verdict: Verdict
    """Whether the metric met the prediction, or the run failed"""

    error: str | None
    """Why the run failed, none unless the verdict is failed"""


class ThreadExperiment(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    experiment: ExperimentRead
    """The experiment"""

    run: ExperimentRunRead | None
    """One of its runs, none until one ended"""

    active: bool
    """Whether the research agent's run that declared it is still going"""
