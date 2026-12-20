from uuid import uuid4

import mlflow
import pytest
from mlflow.entities import AssessmentSource

from src.core.config import get_settings
from src.evals.calibration import calibrate, calibration
from src.evals.errors import TooFewLabels
from src.infrastructure import configure_run_traces, traced_run
from tests.evals.conftest import Gateway


def _labelled(answer: str, answered: bool) -> None:
    """A traced run that answered answer, which the user labels answered or not"""
    with traced_run(
        "zumi", "user", "t", uuid4(), "research", "real", "Who wrote it?"
    ) as span:
        span.set_outputs(answer)
    mlflow.flush_trace_async_logging()
    mlflow.log_feedback(
        trace_id=span.trace_id,
        name="answered",
        value=answered,
        source=AssessmentSource(source_type="HUMAN", source_id="user"),
    )


def test_a_judge_is_calibrated_only_when_it_agrees_with_enough_of_the_users_labels(
    gateway: Gateway, mlflow_experiment: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__CALIBRATION_MIN_LABELS", "4")
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__CALIBRATION_AGREEMENT_PERCENT", "75")
    settings = get_settings()
    connecting = configure_run_traces(settings)
    assert connecting is not None
    connecting.join()
    gateway.verdict = lambda prompt: "Ada Lovelace" in prompt
    for answer, answered in [
        ("Ada Lovelace.", True),
        ("Ada Lovelace wrote it.", True),
        ("I'd rather not say.", False),
    ]:
        _labelled(answer, answered)

    with pytest.raises(TooFewLabels):
        calibrate(settings, "answered")
    assert calibration(settings, "answered") == "uncalibrated"

    _labelled("It was Ada Lovelace's notes.", False)
    assert calibrate(settings, "answered") == "calibrated"

    _labelled("Babbage, perhaps.", True)
    assert calibrate(settings, "answered") == "failed"
    assert calibration(settings, "answered") == "failed"
    assert calibration(settings, "checklist") == "uncalibrated"
