from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self, override

from dotenv import load_dotenv
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

_APP_NAME = "harness"

_ROOT_PATH = Path(__file__).resolve().parents[2]
_DEFAULT_TOML = _ROOT_PATH / "config.toml"
_DEFAULT_ENV_FILE = _ROOT_PATH / ".env"

load_dotenv(_DEFAULT_ENV_FILE, override=False)

Env = Literal["dev", "staging", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["json", "console"]

Instrumentation = Literal["langchain"]

Family = Literal["claude", "glm", "openai"]
"""A model family, which picks the provider its models run on"""


class AppSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str = _APP_NAME
    """Application name"""

    env: Env = "dev"
    """Execution environment

    dev: Local device development environment
    staging: Environment for integration and testing
    prod: Production environment
    """

    version: str = "0.1.0"
    """Application's version"""

    host: str = "127.0.0.1"
    """Host address to bind the server to"""

    port: int = 8300
    """Port to listen on"""

    workers: int = 1
    """Number of uvicorn worker processes"""

    log_level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    """Uvicorn log level"""

    access_log: bool = True
    """Enable uvicorn access log"""


class TraceRedactionSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    hide_inputs: bool = False
    """Hide everything a span received: the input value (replaced with
    "__REDACTED__"), LLM input messages, prompts, tool definitions and input
    images"""

    hide_outputs: bool = False
    """Hide everything a span produced: the output value (replaced with
    "__REDACTED__"), LLM output messages, choices and output images"""

    hide_input_messages: bool = False
    """Drop LLM input messages from spans, keeping the span's input value"""

    hide_output_messages: bool = False
    """Drop LLM output messages from spans, keeping the span's output value"""

    hide_input_text: bool = False
    """Redact only the text of LLM input messages, keeping roles and message
    structure"""

    hide_output_text: bool = False
    """Redact only the text of LLM output messages, keeping roles and message
    structure"""

    hide_input_images: bool = False
    """Drop images from LLM input messages"""

    hide_embedding_vectors: bool = False
    """Redact embedding vectors"""

    hide_embeddings_text: bool = False
    """Redact the text that was embedded"""

    hide_llm_invocation_parameters: bool = False
    """Drop LLM invocation parameters, e.g. model name, temperature and max
    tokens"""

    base64_image_max_length: int = 32_000
    """Maximum length of a base64 image data URI kept on a span; longer
    images are redacted"""


class ObservabilitySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    service_name: str = _APP_NAME
    """Application service name"""

    log_level: LogLevel = "INFO"
    """Application log level"""

    log_format: LogFormat = "json"
    """Logging format"""

    tracing_enabled: bool = False
    """Whether to export traces over OTLP

    If enabled, otlp_endpoint must be supplied
    """

    metrics_enabled: bool = False
    """Whether to export metrics over OTLP

    If enabled, otlp_endpoint must be supplied
    """

    metrics_export_interval_ms: int = Field(default=60_000, gt=0)
    """Interval between metric exports in milliseconds"""

    otlp_endpoint: HttpUrl | None = None
    """OTLP HTTP base endpoint shared by traces and metrics,
    e.g. http://localhost:4318"""

    otlp_headers: SecretStr | None = None
    """OTLP headers as comma separated key=value pairs,
    ignored when neither tracing nor metrics is enabled"""

    instrumentations: tuple[Instrumentation, ...] = ()
    """OpenInference instrumentations to enable when tracing is on"""

    trace_redaction: TraceRedactionSettings = TraceRedactionSettings()
    """What instrumented spans hide or redact"""

    @model_validator(mode="after")
    def _exporters_require_endpoint(self) -> ObservabilitySettings:
        for signal, enabled in (
            ("tracing", self.tracing_enabled),
            ("metrics", self.metrics_enabled),
        ):
            if enabled and self.otlp_endpoint is None:
                raise ValueError(
                    f"observability.{signal}_enabled is True but otlp_endpoint is not set"
                )
        return self


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: SecretStr = SecretStr("postgresql+psycopg://zumi:zumi@localhost:5433/zumi")
    """SQLAlchemy async URL of the harness's Postgres, on psycopg"""

    schema_name: str = Field(default="harness", pattern=r"^[a-z_][a-z0-9_]*$")
    """The schema that holds every table of the harness"""

    pool_size: int = Field(default=5, gt=0)
    """Connections each pool keeps open"""


class RunSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    heartbeat_s: float = Field(default=10, gt=0)
    """How often a process marks the runs it works on as alive"""

    sweep_s: float = Field(default=15, gt=0)
    """How often a process looks for runs whose process stopped marking them alive"""

    dead_after_s: float = Field(default=30, gt=0)
    """A running run not marked alive for this long is taken over"""

    resume_within_s: float = Field(default=600, gt=0)
    """A taken-over run started this recently resumes; an older one ends as a
    timeout"""

    poll_s: float = Field(default=5, gt=0)
    """Longest a reader waits for a run's next event before looking again, in case
    a notification was missed"""

    max_workers: int = Field(default=4, ge=1)
    """Most runs one process works on at once"""

    max_attempts: int = Field(default=3, ge=1)
    """Most times a run is taken over and resumed before it ends as a timeout"""

    pending_timeout_s: float = Field(default=600, gt=0)
    """A run that waits this long for a free worker on any process ends as a
    timeout"""

    wake_cancel_s: float = Field(default=20, gt=0)
    """Longest a user's new run waits for the wake run on its thread it cancels to
    end, before it is refused as the thread being busy"""

    cancel_wait_s: float = Field(default=20, gt=0)
    """Longest cancel_async_task waits for the task's run it cancels to end"""

    max_wake_attempts: int = Field(default=3, ge=1)
    """Most times a wake that fails is tried; waiting for a busy thread uses none, and
    after them the thread's next run tells the news"""

    wake_retry_s: float = Field(default=30, gt=0)
    """How long after a wake failed it is tried again"""

    @model_validator(mode="after")
    def _lease_outlives_heartbeats(self) -> Self:
        """Refuses a dead_after_s shorter than two heartbeats"""
        if self.dead_after_s < 2 * self.heartbeat_s:
            raise ValueError("runs.dead_after_s must be at least twice heartbeat_s")
        return self

    @model_validator(mode="after")
    def _cancel_waits_outlast_a_heartbeat_and_a_poll(self) -> Self:
        """Refuses a wake_cancel_s or cancel_wait_s no longer than a heartbeat, which
        sees every cancel a notification missed, and a poll, which sees every end one
        missed"""
        for field, wait_s in (
            ("wake_cancel_s", self.wake_cancel_s),
            ("cancel_wait_s", self.cancel_wait_s),
        ):
            if wait_s <= self.heartbeat_s + self.poll_s:
                raise ValueError(
                    f"runs.{field} must be longer than heartbeat_s and poll_s together"
                )
        return self


class NatsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str | None = None
    """The NATS server with JetStream, such as nats://127.0.0.1:4222 or Synadia Cloud's
    tls://connect.ngs.global; without it messages to other services wait in the
    outbox"""

    credentials: Path | None = None
    """The credentials file the harness signs in to NATS with, such as a Synadia Cloud
    user's .creds file; none for a server that asks for none"""

    runs_started_stream: str = Field(
        default="runs_started", pattern=r"^[A-Za-z0-9_-]+$"
    )
    """The limits stream of the runs.started subject"""

    citations_refresh_stream: str = Field(
        default="citations_refresh", pattern=r"^[A-Za-z0-9_-]+$"
    )
    """The work-queue stream of the citations.refresh subject, which the Zumi API
    reads"""

    runs_started_max_age: timedelta = Field(default=timedelta(hours=24), gt=timedelta())
    """How long the runs.started stream keeps a message"""

    duplicate_window_s: float = Field(default=120, gt=0)
    """How long each stream remembers a message's Nats-Msg-Id, dropping a republish
    with the same id"""

    relay_s: float = Field(default=5, gt=0)
    """How often a process publishes the outbox rows left unpublished"""

    @model_validator(mode="after")
    def _duplicates_dropped_within_max_age(self) -> Self:
        """Refuses a duplicate window longer than runs.started keeps a message"""
        if self.duplicate_window_s > self.runs_started_max_age.total_seconds():
            raise ValueError(
                "nats.duplicate_window_s must not be longer than runs_started_max_age"
            )
        return self


class AuthSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    issuer: str = "http://localhost:8180/realms/zumi"
    """The Keycloak realm every token must be issued by, its iss claim"""

    jwks_url: str = "http://localhost:8180/realms/zumi/protocol/openid-connect/certs"
    """Where the realm's signing keys are fetched from, which inside Docker is
    Keycloak's own address rather than the issuer's"""

    audience: str = "zumi-harness"
    """The audience every token must name in its aud claim"""

    leeway_s: float = Field(default=30, ge=0)
    """Seconds of clock skew allowed when checking exp and nbf"""

    algorithms: tuple[str, ...] = ("RS256",)
    """The signing algorithms a token may use"""

    token_url: str = "http://localhost:8180/realms/zumi/protocol/openid-connect/token"
    """Where the harness exchanges a caller's token for one another service accepts,
    which inside Docker is Keycloak's own address rather than the issuer's"""

    client_id: str = "zumi-harness"
    """The harness's own client in the realm, which exchanges callers' tokens and signs
    in as the harness"""


class McpSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str | None = None
    """The Zumi API's MCP endpoint, such as http://127.0.0.1:8500/api/mcp; no MCP tools
    are loaded when it is not set"""

    api_url: str | None = None
    """The Zumi API's base URL, such as http://127.0.0.1:8500, which registers runs and
    issues their run tokens"""

    audience: str = "zumi-api"
    """The Zumi API's client, which the caller's token is exchanged for to register a
    run"""

    timeout_s: float = Field(default=30, gt=0)
    """Longest wait on the MCP server's or the Zumi API's answer to one request"""

    renew_before_s: float = Field(default=30, ge=0)
    """How long before a run token or the harness's own token expires that it is
    fetched again"""


class ZumiApiSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    register_attempts: int = Field(default=3, ge=1)
    """Most times the harness tries to register a user's run, trying again only after
    a network error or a 5xx answer, before it ends as tools_unavailable"""

    register_backoff_s: float = Field(default=2, ge=0)
    """How long the harness waits between two tries at registering a run"""

    register_margin_s: float = Field(default=300, gt=0)
    """How long past register_attempts times register_backoff_s a run may stay
    registering before the sweep ends it as tools_unavailable"""

    @property
    def registering_timeout_s(self) -> float:
        """How long a run may stay registering before the sweep ends it"""
        return self.register_attempts * self.register_backoff_s + self.register_margin_s


PAID_PROVIDERS = ("tavily", "exa", "brave")
"""The providers a tool's call can cost money at"""


class TokenPrices(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    input_per_mtok: Decimal = Field(ge=0)
    """The price of a million input tokens neither read from the cache nor written to
    it"""

    output_per_mtok: Decimal = Field(ge=0)
    """The price of a million output tokens, reasoning included"""

    cached_read_per_mtok: Decimal = Field(ge=0)
    """The price of a million input tokens read from the cache"""

    cache_write_per_mtok: Decimal = Field(ge=0)
    """The price of a million input tokens written to the cache, for 5 minutes where the
    provider prices how long it keeps them"""

    cache_write_1h_per_mtok: Decimal = Field(ge=0)
    """The price of a million input tokens written to the cache for an hour"""


class LongRequestPrices(TokenPrices):
    over_input_tokens: int = Field(gt=0)
    """The input tokens a request must be over to cost these prices, all of it"""


class ModelPrice(TokenPrices):
    long_request: LongRequestPrices | None = None
    """What a long request costs instead, none when every request costs the same"""


class SpendSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    """The currency of every price and limit here, by its ISO 4217 code"""

    daily_limit: float = Field(default=5.0, gt=0)
    """The most one user's runs may spend in a UTC day: at it, the research agent
    refuses to start research, and research running stops"""

    prices: dict[str, ModelPrice] = {}
    """Each model's price, by its name in [models]"""

    tool_prices: dict[str, Decimal] = {}
    """The price of a tool call each paid provider answers, by the provider the call
    names, such as brave"""


class SummarizationSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    trigger_tokens: int = Field(default=100_000, gt=0)
    """Tokens a thread holds before it is summarised"""

    keep_messages: int = Field(default=20, gt=0)
    """The latest messages a summary leaves as they are"""


class MemorySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str | None = None
    """Hindsight's API, such as http://127.0.0.1:8890; the agents remember nothing
    across chats when it is not set"""

    timeout_s: float = Field(default=10, gt=0)
    """Longest one recall or one retain may take, with all its calls to Hindsight"""

    recall_budget: Literal["low", "mid", "high"] = "low"
    """How much searching Hindsight does to recall the memories that match a message"""

    recall_max_tokens: int = Field(default=1024, gt=0)
    """Most tokens of memories recalled for one message"""

    retain_async: bool = True
    """Whether Hindsight extracts a turn's memories after it answers the retain, so a
    turn never waits on extraction"""


class AgentSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str
    """Agent name, such as sothoth"""

    path: Path
    """The agent's profile.yaml, relative to the app folder; its folder holds
    system.md and skills/"""

    family: Family
    """Model family the model belongs to, such as openai, which picks its provider"""

    model: str
    """Exact model the agent runs on, such as gpt-6-luna; one [models] offers"""

    @field_validator("path")
    @classmethod
    def _from_app_folder(cls, path: Path) -> Path:
        """Reads a relative path from the app folder"""
        return path if path.is_absolute() else _ROOT_PATH / path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ZUMI_HARNESS_",
        env_nested_delimiter="__",
        env_file=str(_DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
        frozen=True,
        validate_default=True,
        toml_file=str(_DEFAULT_TOML),
        use_attribute_docstrings=True,
    )

    app: AppSettings = Field(default_factory=AppSettings)
    """Application and uvicorn server settings"""

    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)
    """Logging, tracing and metrics settings"""

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    """The Postgres that keeps threads, runs, transcripts and checkpoints"""

    runs: RunSettings = Field(default_factory=RunSettings)
    """How processes keep their runs alive and take over those of stopped ones"""

    auth: AuthSettings = Field(default_factory=AuthSettings)
    """How callers' Keycloak tokens are checked"""

    mcp: McpSettings = Field(default_factory=McpSettings)
    """The Zumi API's MCP server, which holds the tools that need credentials, such as
    web search, and the user's own tools"""

    zumi_api: ZumiApiSettings = Field(default_factory=ZumiApiSettings)
    """How the harness registers runs at the Zumi API"""

    nats: NatsSettings = Field(default_factory=NatsSettings)
    """NATS JetStream, which carries the messages to other services"""

    summarization: SummarizationSettings = Field(default_factory=SummarizationSettings)
    """When a thread is summarised"""

    memory: MemorySettings = Field(default_factory=MemorySettings)
    """Hindsight, which keeps what the user says about themselves across chats"""

    spend: SpendSettings = Field(default_factory=SpendSettings)
    """What each model costs and how much one user may spend a day"""

    models: dict[Family, tuple[str, ...]] = {}
    """The models agents can run on, by family, read from config.toml's [models]"""

    agents: tuple[AgentSettings, ...] = ()
    """Every agent the app builds, read from config.toml's [[agents]] tables"""

    reasoning_effort: Literal["low", "medium", "high"] = "low"
    """How hard claude and openai models reason before answering"""

    max_tokens: int = Field(default=32_000, gt=0)
    """Most tokens one model call may write, its reasoning included; an answer that
    reaches it is cut there"""

    recursion_limit: int = Field(default=350, gt=0)
    """Most graph steps one run may take before it fails; each model call and each
    tool call is a step"""

    gateway_url: HttpUrl | None = Field(
        default=None, validation_alias=AliasChoices("AIGW_BASE_URL", "gateway_url")
    )
    """OpenAI-compatible gateway that serves the glm model family"""

    gateway_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("AIGW_API_KEY", "gateway_key")
    )
    """Key for the model gateway"""

    client_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "KEYCLOAK_HARNESS_CLIENT_SECRET", "client_secret"
        ),
    )
    """The secret of the harness's client in the realm, which exchanging a token and
    signing in as the harness need"""

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(
                settings_cls,
                toml_file=os.environ.get("ZUMI_HARNESS_CONFIG", _DEFAULT_TOML),
            ),
            file_secret_settings,
        )

    @model_validator(mode="after")
    def _mcp_has_api_and_client_secret(self) -> Self:
        """Refuses an MCP server without the Zumi API that issues its run tokens or the
        client secret the harness signs in with"""
        if self.mcp.url is not None and self.client_secret is None:
            raise ValueError("mcp.url is set but KEYCLOAK_HARNESS_CLIENT_SECRET is not")
        if self.mcp.url is not None and self.mcp.api_url is None:
            raise ValueError("mcp.url is set but mcp.api_url is not")
        return self

    @model_validator(mode="after")
    def _whatever_costs_has_a_price(self) -> Self:
        """Refuses a model [models] offers that [spend.prices] gives no price, and a
        paid provider [spend.tool_prices] gives none"""
        for family, names in self.models.items():
            for name in names:
                if name not in self.spend.prices:
                    raise ValueError(f"{family} {name} has no price in [spend.prices]")
        for provider in PAID_PROVIDERS:
            if provider not in self.spend.tool_prices:
                raise ValueError(f"{provider} has no price in [spend.tool_prices]")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get settings instance, singleton per process"""
    return Settings()
