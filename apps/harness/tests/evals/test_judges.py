import os

import mlflow
import pytest
from mlflow.genai.scorers import get_scorer
from mlflow.tracking._tracking_service.utils import _get_store
from pydantic import ValidationError

from src.core.config import Settings, get_settings
from src.evals import build_judge, stop_judges, sync_judges
from src.evals.errors import EvalsModelUnset
from tests.evals.conftest import Gateway


def test_an_eval_judge_reaches_the_evals_model_with_its_key(gateway: Gateway):
    judge = build_judge(get_settings(), "answered", online=False)

    feedback = judge(
        inputs={"question": "Who wrote the first program?"},
        outputs="Ada Lovelace, in 1843.",
    )

    assert feedback.value is True
    [(path, authorization, model, prompt)] = gateway.requests
    assert (path, authorization, model) == (
        "/v1/chat/completions",
        "Bearer evals-key",
        "judge-model",
    )
    assert "Who wrote the first program?" in prompt
    assert "Ada Lovelace, in 1843." in prompt


def test_an_eval_judge_without_the_evals_model_is_refused():
    settings = get_settings().model_copy(update={"evals_model_name": None})

    with pytest.raises(EvalsModelUnset):
        build_judge(settings, "answered", online=False)


@pytest.mark.skipif(
    not os.environ.get("ZUMI_HARNESS_TEST_LIVE_MODELS"),
    reason="ZUMI_HARNESS_TEST_LIVE_MODELS is not set, so no evals model runs",
)
def test_the_configured_answered_judge_tells_an_answer_from_a_dodge():
    judge = build_judge(get_settings(), "answered", online=False)
    question = {"question": "What year did Ada Lovelace publish her notes?"}

    assert judge(inputs=question, outputs="She published them in 1843.").value is True
    assert (
        judge(inputs=question, outputs="I'd rather talk about Babbage.").value is False
    )


def test_an_eval_judge_naming_a_model_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "ZUMI_HARNESS_JUDGES",
        '[{"name": "answered", "family": "glm", "model": "glm-5.3"}]',
    )

    with pytest.raises(ValidationError, match="takes no family or model"):
        Settings()


def test_syncing_starts_each_online_judge_on_real_runs_and_stopping_stops_it(
    gateway: Gateway, mlflow_experiment: str
):
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)

    assert sync_judges(settings, calibrated=()) == []
    assert sync_judges(settings, calibrated=("answered", "checklist")) == ["answered"]
    started = get_scorer(name="answered")
    assert (started.sample_rate, started.filter_string) == (1.0, "tags.source = 'real'")
    assert started.model == "gateway:/answered"
    endpoint = _get_store().get_gateway_endpoint(name="answered")
    assert [model.model_definition.model_name for model in endpoint.model_mappings] == [
        "judge-model"
    ]
    assert stop_judges(settings) == ["answered"]
    assert get_scorer(name="answered").sample_rate == 0
