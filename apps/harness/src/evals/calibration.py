from typing import Literal

import mlflow
from mlflow.entities import Feedback

from src.agents.prompt import prompt_version
from src.core.config import Settings
from src.evals.errors import TooFewLabels
from src.evals.judges import PROMPTS, build_judge, judge_settings

Calibration = Literal["calibrated", "failed", "uncalibrated"]
"""Whether a judge's latest calibration on its current model and prompt passed,
failed, or hasn't run"""


def _filter(settings: Settings, name: str) -> str:
    """The MLflow run filter for calibrations of the judge's current model and prompt"""
    return (
        f"tags.kind = 'calibration' and tags.judge = '{name}' "
        f"and params.model = '{judge_settings(settings, name).model}' "
        f"and params.prompt_version = '{prompt_version(PROMPTS / f'{name}.md')}'"
    )


def record_calibration(
    settings: Settings, name: str, agreed: int, labels: int
) -> Calibration:
    """Records the judge's agreement with labels of the user's labels as a calibration
    MLflow run of its current model and prompt; calibrated at [evals]
    calibration_agreement_percent or more"""
    percent = 100 * agreed / labels
    calibration: Calibration = (
        "calibrated"
        if percent >= settings.evals.calibration_agreement_percent
        else "failed"
    )
    with mlflow.start_run(
        tags={"kind": "calibration", "judge": name, "calibration": calibration}
    ):
        mlflow.log_params(
            {
                "model": judge_settings(settings, name).model,
                "prompt_version": prompt_version(PROMPTS / f"{name}.md"),
            }
        )
        mlflow.log_metrics({"agreement_percent": percent, "labels": labels})
    return calibration


def calibration(settings: Settings, name: str) -> Calibration:
    """The judge's latest calibration on its current model and prompt"""
    found = mlflow.search_runs(
        filter_string=_filter(settings, name),
        order_by=["attributes.start_time DESC"],
        max_results=1,
        output_format="list",
    )
    if not found:
        return "uncalibrated"
    return (
        "calibrated" if found[0].data.tags["calibration"] == "calibrated" else "failed"
    )


def calibrate(settings: Settings, name: str) -> Calibration:
    """Runs the judge on every trace in the current experiment the user labelled with
    feedback of the judge's name, a checklist label with its item in the metadata, and
    records how often it agrees; raises TooFewLabels below [evals]
    calibration_min_labels"""
    judge = build_judge(settings, name, online=False)
    labelled = [
        (trace, label)
        for trace in mlflow.search_traces(return_type="list")
        for label in trace.info.assessments
        if isinstance(label, Feedback)
        and label.name == name
        and label.source.source_type == "HUMAN"
    ]
    if len(labelled) < settings.evals.calibration_min_labels:
        raise TooFewLabels(name, len(labelled), settings.evals.calibration_min_labels)
    agreed = 0
    for trace, label in labelled:
        root = next(span for span in trace.data.spans if span.parent_id is None)
        item = (label.metadata or {}).get("item")
        verdict = judge(
            inputs={"question": (root.inputs or {}).get("question", "")},
            outputs=str(root.outputs or ""),
            expectations=None if item is None else {"item": item},
        )
        agreed += verdict.value == label.value
    return record_calibration(settings, name, agreed, len(labelled))
