import os
import re

import mlflow
import pytest
from mlflow.genai.scorers import get_scorer
from mlflow.tracking._tracking_service.utils import _get_store
from pydantic import ValidationError

from src.core.config import Settings, get_settings
from src.evals import build_judge, stop_judges, sync_judges
from tests.evals.conftest import Gateway


def test_a_glm_judge_reaches_its_model_through_the_gateway_with_the_gateways_key(
    gateway: Gateway,
):
    judge = build_judge(get_settings(), "answered", online=False)

    feedback = judge(
        inputs={"question": "Who wrote the first program?"},
        outputs="Ada Lovelace, in 1843.",
    )

    assert feedback.value is True
    [(path, authorization, model, prompt)] = gateway.requests
    assert (path, authorization, model) == (
        "/v1/chat/completions",
        "Bearer gateway-key",
        "glm-5.3",
    )
    assert "Who wrote the first program?" in prompt
    assert "Ada Lovelace, in 1843." in prompt


@pytest.mark.skipif(
    not os.environ.get("ZUMI_HARNESS_TEST_LIVE_MODELS"),
    reason="ZUMI_HARNESS_TEST_LIVE_MODELS is not set, so no glm model runs",
)
def test_the_configured_answered_judge_tells_an_answer_from_a_dodge():
    judge = build_judge(get_settings(), "answered", online=False)
    question = {"question": "What year did Ada Lovelace publish her notes?"}

    assert judge(inputs=question, outputs="She published them in 1843.").value is True
    assert (
        judge(inputs=question, outputs="I'd rather talk about Babbage.").value is False
    )


@pytest.mark.parametrize(
    ("judge", "refused"),
    [
        (
            {"family": "openai", "model": "gpt-6-luna"},
            "the family of an agent it grades",
        ),
        ({"family": "glm", "model": "glm-9"}, "which [models] does not offer"),
    ],
)
def test_a_judge_of_a_graded_family_or_an_unoffered_model_is_refused(
    monkeypatch: pytest.MonkeyPatch, judge: dict[str, str], refused: str
):
    monkeypatch.setenv(
        "ZUMI_HARNESS_JUDGES",
        f'[{{"name": "answered", "family": "{judge["family"]}", "model": "{judge["model"]}"}}]',
    )

    with pytest.raises(ValidationError, match=re.escape(refused)):
        Settings()


def test_the_environment_replaces_the_judges(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "ZUMI_HARNESS_JUDGES",
        '[{"name": "answered", "family": "claude", "model": "claude-sonnet-5-5"}, '
        '{"name": "deep_research_grader", "agent": "sothoth", "family": "glm", '
        '"model": "glm-5.3"}]',
    )

    assert [(judge.name, judge.model) for judge in Settings().judges] == [
        ("answered", "claude-sonnet-5-5"),
        ("deep_research_grader", "glm-5.3"),
    ]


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
    assert started.model == "gateway:/glm-5.3"
    endpoint = _get_store().get_gateway_endpoint(name="glm-5.3")
    assert [model.model_definition.model_name for model in endpoint.model_mappings] == [
        "glm-5.3"
    ]
    assert stop_judges(settings) == ["answered"]
    assert get_scorer(name="answered").sample_rate == 0
