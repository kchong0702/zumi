from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr


class RuntimeObservabilitySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    service_name: str | None = None
    """The service name on the runtime's logs, traces and metrics"""

    log_level: str | None = None
    """The runtime's log filter, such as info or agent_runtime=debug"""

    log_format: Literal["json", "text"] | None = None
    """How the runtime writes its log lines"""

    tracing_enabled: bool | None = None
    """Whether the runtime exports traces over OTLP"""

    trace_level: str | None = None
    """The lowest level of the spans it exports"""

    metrics_enabled: bool | None = None
    """Whether the runtime exports metrics over OTLP"""

    otlp_endpoint: HttpUrl | None = None
    """The OTLP HTTP base endpoint, such as http://localhost:4318"""


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    database_url: SecretStr
    """The Postgres URL of the database whose schema holds the runtime's tables"""

    schema_name: str | None = None
    """The schema that holds the runtime's tables, if not the runtime's default"""

    observability: RuntimeObservabilitySettings = RuntimeObservabilitySettings()
    """The runtime's telemetry; a setting left out keeps the runtime's default"""

    max_message_size: int = Field(default=64 * 1024 * 1024, gt=0)
    """The largest gRPC message either side sends, in bytes"""

    start_timeout: timedelta = timedelta(seconds=30)
    """How long the runtime may take to report SERVING"""

    stop_timeout: timedelta = timedelta(seconds=10)
    """How long the runtime may take to exit once its stdin closes"""

    overrides: dict[str, str] = {}
    """More runtime settings by section and key, such as leases.heartbeat = 10s"""

    def environment(self) -> dict[str, str]:
        """The AGENT_RUNTIME_ variables that give the runtime these settings"""
        observability = self.observability.model_dump(mode="json", exclude_none=True)
        values = {
            "database.url": self.database_url.get_secret_value(),
            "server.max_message_size": self.max_message_size,
            **({"database.schema_name": self.schema_name} if self.schema_name else {}),
            **{f"observability.{key}": value for key, value in observability.items()},
            **self.overrides,
        }
        return {
            f"AGENT_RUNTIME_{key.upper().replace('.', '__')}": str(value).lower()
            if isinstance(value, bool)
            else str(value)
            for key, value in values.items()
        }
