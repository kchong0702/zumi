import pytest
from pydantic import ValidationError

from src.core.config import RunSettings, Settings


def test_a_run_lease_shorter_than_two_heartbeats_is_refused():
    with pytest.raises(ValidationError, match="at least twice heartbeat_s"):
        RunSettings(heartbeat_s=10, dead_after_s=15)


@pytest.mark.parametrize("field", ["sweep_s", "poll_s", "max_workers", "max_attempts"])
def test_run_settings_below_their_least_are_refused(field: str):
    with pytest.raises(ValidationError, match=field):
        RunSettings.model_validate({field: 0})


def test_an_mcp_hub_without_the_harness_client_secret_is_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("KEYCLOAK_HARNESS_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", "http://127.0.0.1:8080/api/mcp")

    with pytest.raises(ValidationError, match="KEYCLOAK_HARNESS_CLIENT_SECRET"):
        Settings()


def test_an_mcp_hub_without_the_zumi_api_is_refused(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("KEYCLOAK_HARNESS_CLIENT_SECRET", "secret")
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", "http://127.0.0.1:8080/api/mcp")

    with pytest.raises(ValidationError, match="mcp_hub.api_url"):
        Settings()
