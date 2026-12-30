import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.core.config import (
    E2BBrowser,
    ObservabilitySettings,
    RunSettings,
    Settings,
)

pytestmark = pytest.mark.usefixtures("isolate_env")


def test_exporters_disabled_by_default():
    obs = ObservabilitySettings()

    assert obs.tracing_enabled is False
    assert obs.metrics_enabled is False
    assert obs.otlp_endpoint is None


@pytest.mark.parametrize("signal", ["tracing", "metrics"])
def test_enabled_signal_requires_endpoint(signal):
    with pytest.raises(ValidationError, match=f"{signal}_enabled is True"):
        ObservabilitySettings(**{f"{signal}_enabled": True})


def test_env_overrides_toml(monkeypatch):
    monkeypatch.setenv(
        "ZUMI_HARNESS_OBSERVABILITY__OTLP_ENDPOINT", "http://collector:4318"
    )
    monkeypatch.setenv("ZUMI_HARNESS_OBSERVABILITY__TRACING_ENABLED", "true")
    monkeypatch.setenv("ZUMI_HARNESS_OBSERVABILITY__METRICS_EXPORT_INTERVAL_MS", "5000")
    monkeypatch.setenv("ZUMI_HARNESS_APP__ENV", "staging")

    settings = Settings(_env_file=None)

    assert str(settings.observability.otlp_endpoint) == "http://collector:4318/"
    assert settings.observability.metrics_export_interval_ms == 5000
    assert settings.observability.tracing_enabled is True
    assert settings.observability.instrumentations == ("langchain",)
    assert settings.app.env == "staging"
    assert settings.app.name == "harness"


def test_otlp_headers_are_secret(monkeypatch):
    monkeypatch.setenv(
        "ZUMI_HARNESS_OBSERVABILITY__OTLP_ENDPOINT", "http://collector:4318"
    )
    monkeypatch.setenv(
        "ZUMI_HARNESS_OBSERVABILITY__OTLP_HEADERS", "Authorization=Basic abc"
    )

    settings = Settings(_env_file=None)

    assert "abc" not in repr(settings.observability)
    assert (
        settings.observability.otlp_headers.get_secret_value()
        == "Authorization=Basic abc"
    )


def test_a_run_lease_shorter_than_two_heartbeats_is_refused():
    with pytest.raises(ValidationError, match="at least twice heartbeat_s"):
        RunSettings(heartbeat_s=10, dead_after_s=15)


@pytest.mark.parametrize("field", ["wake_cancel_s", "cancel_wait_s"])
def test_a_cancel_wait_no_longer_than_a_heartbeat_and_a_poll_is_refused(field: str):
    with pytest.raises(
        ValidationError,
        match=f"runs.{field} must be longer than heartbeat_s and poll_s",
    ):
        RunSettings.model_validate({"heartbeat_s": 10, "poll_s": 5, field: 15})


@pytest.mark.parametrize("field", ["sweep_s", "poll_s", "max_workers", "max_attempts"])
def test_run_settings_below_their_least_are_refused(field: str):
    with pytest.raises(ValidationError, match=field):
        RunSettings.model_validate({field: 0})


def test_an_mcp_server_without_the_harness_client_secret_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("KEYCLOAK_HARNESS_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", "http://127.0.0.1:8080/api/mcp")

    with pytest.raises(ValidationError, match="KEYCLOAK_HARNESS_CLIENT_SECRET"):
        Settings()


def test_an_mcp_server_without_the_zumi_api_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEYCLOAK_HARNESS_CLIENT_SECRET", "secret")
    monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", "http://127.0.0.1:8080/api/mcp")

    with pytest.raises(ValidationError, match="mcp.api_url"):
        Settings()


def test_a_browser_on_e2b_without_the_e2b_key_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    monkeypatch.setenv("ZUMI_HARNESS_BROWSER__TRANSPORT", "e2b")

    with pytest.raises(ValidationError, match="E2B_API_KEY"):
        Settings()


def test_a_browser_on_e2b_comes_with_the_sandbox_settings_and_key_that_start_it(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("E2B_API_KEY", "e2b-team-key")
    monkeypatch.setenv("ZUMI_HARNESS_BROWSER__TRANSPORT", "e2b")
    monkeypatch.setenv("ZUMI_HARNESS_SANDBOX__TIMEOUT_S", "60")

    browser = Settings().browser_connection

    assert isinstance(browser, E2BBrowser)
    assert browser.api_key.get_secret_value() == "e2b-team-key"
    assert browser.sandbox.timeout_s == 60


def test_a_support_model_the_config_does_not_offer_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_COMPLETION_GATE__SUPPORT_MODEL", "glm-9")

    with pytest.raises(ValidationError, match="support checks run glm glm-9"):
        Settings()


def test_a_report_cap_not_below_the_gate_answer_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_DEEP_RESEARCH__MAX_REPORT_CHARS", "40000")

    with pytest.raises(
        ValidationError,
        match="deep_research.max_report_chars must be less than "
        "completion_gate.max_answer_chars",
    ):
        Settings()


def _judges(**changed: str) -> str:
    return json.dumps(
        [
            {
                "name": "deep_research_grader",
                "agent": "sothoth",
                "family": "glm",
                "model": "glm-5.3",
                **changed,
            }
        ]
    )


def test_the_deep_research_grader_is_the_judge_it_names():
    grader = Settings().grader

    assert grader is not None
    assert (grader.name, grader.agent, grader.family, grader.model) == (
        "deep_research_grader",
        "sothoth",
        "glm",
        "glm-5.3",
    )


@pytest.mark.parametrize(
    ("changed", "refusal"),
    [
        (
            {"family": "openai", "model": "gpt-6-luna"},
            "judge deep_research_grader is a openai model, the family of an agent it grades",
        ),
        (
            {"model": "glm-9"},
            r"judge deep_research_grader runs glm glm-9, which \[models\] does not offer",
        ),
        (
            {"agent": "nyarlathotep"},
            (
                r"judge deep_research_grader judges nyarlathotep, which no "
                r"\[\[agents\]\] table builds"
            ),
        ),
    ],
)
def test_a_judge_that_cannot_judge_its_agent_is_refused(
    monkeypatch: pytest.MonkeyPatch, changed: dict[str, str], refusal: str
):
    monkeypatch.setenv("ZUMI_HARNESS_JUDGES", _judges(**changed))

    with pytest.raises(ValidationError, match=refusal):
        Settings()


def test_a_grader_naming_no_judge_of_the_research_agent_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ZUMI_HARNESS_DEEP_RESEARCH__GRADER", "nobody")

    with pytest.raises(
        ValidationError, match=r"deep_research.grader names no \[\[judges\]\] table"
    ):
        Settings()


def test_a_model_with_no_price_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ZUMI_HARNESS_MODELS", '{"openai": ["gpt-6-luna", "gpt-9"]}')

    with pytest.raises(ValidationError, match="openai gpt-9 has no price"):
        Settings()


def test_a_memory_model_with_no_price_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ZUMI_HARNESS_MEMORY__URL", "http://127.0.0.1:8890")
    monkeypatch.setenv("ZUMI_HARNESS_MEMORY__MODEL", "gpt-9")

    with pytest.raises(ValidationError, match="the memory model gpt-9 has no price"):
        Settings()


def test_an_e2b_key_without_a_sandbox_price_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml = tmp_path / "config.toml"
    config = (Path(__file__).parents[2] / "config.toml").read_text()
    toml.write_text(
        config.replace(
            "[spend.sandbox]\nper_vcpu_s = 0.000014\nper_gib_s = 0.0000045\n", ""
        )
    )
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))
    monkeypatch.setenv("E2B_API_KEY", "key")

    with pytest.raises(ValidationError, match="spend.sandbox. has no price"):
        Settings()


@pytest.mark.parametrize("price", ["", "exa = 0\n"])
def test_a_paid_provider_with_no_price_is_refused(
    price: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml = tmp_path / "config.toml"
    config = (Path(__file__).parents[2] / "config.toml").read_text()
    toml.write_text(config.replace("exa = 0.007\n", price))
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    with pytest.raises(ValidationError, match="exa has no price"):
        Settings()


@pytest.mark.parametrize(
    "setting",
    ["LEARNER__TAG_MODEL", "QUIZ__MARK_MODEL", "APPROVALS__CHECK_MODEL"],
)
def test_a_side_model_the_harness_has_no_price_for_is_refused(
    setting: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(f"ZUMI_HARNESS_{setting}", "glm-9")

    with pytest.raises(ValidationError, match="glm-9, which .models. does not offer"):
        Settings()
