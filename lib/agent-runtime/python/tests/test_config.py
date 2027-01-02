from pydantic import SecretStr

from agent_runtime import RuntimeObservabilitySettings, RuntimeSettings


def test_settings_become_runtime_variables() -> None:
    settings = RuntimeSettings(
        database_url=SecretStr("postgresql://localhost/zumi"),
        schema_name="runtime",
        observability=RuntimeObservabilitySettings(
            log_format="text", tracing_enabled=True
        ),
        max_message_size=1024,
        overrides={"leases.heartbeat": "5s"},
    )

    assert settings.environment() == {
        "AGENT_RUNTIME_DATABASE__URL": "postgresql://localhost/zumi",
        "AGENT_RUNTIME_DATABASE__SCHEMA_NAME": "runtime",
        "AGENT_RUNTIME_SERVER__MAX_MESSAGE_SIZE": "1024",
        "AGENT_RUNTIME_OBSERVABILITY__LOG_FORMAT": "text",
        "AGENT_RUNTIME_OBSERVABILITY__TRACING_ENABLED": "true",
        "AGENT_RUNTIME_LEASES__HEARTBEAT": "5s",
    }
