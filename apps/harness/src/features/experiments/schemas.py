from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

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
    """Each metric the run logged, as the citation checks render it"""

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


class ExperimentRunView(ExperimentCard):
    changed_files: list[str]
    """The files whose code differs from the run before's, none for the first run"""


class ExperimentView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    runs: list[ExperimentRunView]
    """Every run of the experiment, newest first"""

    script_path: str
    """The file the latest run ran"""

    output: str
    """The last of what the latest run printed"""

    edited: bool
    """Whether the user edited its code since its last run, so its notes show Edited
    by you, run again to update"""

    edited_files: list[str]
    """The code's files in the wiki that the user changed last"""


class ShownPrediction(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    metric: str
    """The metric that decides the verdict"""

    operator: Comparison
    """How the metric must compare with threshold for the claim to hold"""

    threshold: str
    """The number the metric is compared with"""


class ShownExperiment(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: UUID
    """The research agent's run that declared it"""

    name: str
    """The experiment's name"""

    claim: str
    """The hypothesis the experiment tests"""

    prediction: ShownPrediction
    """What the result must be for the claim to hold"""

    run: str | None
    """The experiment run's id, such as run_12, none until it ended"""

    verdict: Verdict | None
    """Whether the result met the prediction or the run failed, none until it ended"""

    result: dict[str, str]
    """Each metric the run logged"""

    duration_ms: int | None
    """How long its script ran, none until it ended"""

    code_path: str | None
    """The folder in the user's wiki its code was saved in, none until the research
    agent's run ends, which saves it"""
