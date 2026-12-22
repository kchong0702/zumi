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


def test_a_model_with_no_price_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ZUMI_HARNESS_MODELS", '{"openai": ["gpt-6-luna", "gpt-9"]}')

    with pytest.raises(ValidationError, match="openai gpt-9 has no price"):
        Settings()


def test_a_paid_provider_with_no_price_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml = tmp_path / "config.toml"
    config = (Path(__file__).parents[2] / "config.toml").read_text()
    toml.write_text(config.replace("exa = 0.007\n", ""))
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    with pytest.raises(ValidationError, match="exa has no price"):
        Settings()
