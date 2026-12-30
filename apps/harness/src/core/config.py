from __future__ import annotations

import os
import tempfile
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


class AgentRuntimeSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    schema_name: str = Field(default="agent_runtime", pattern=r"^[a-z_][a-z0-9_]*$")
    """The schema in the harness's database that holds the runtime's tables"""

    overrides: dict[str, str] = {}
    """More runtime settings by section and key, such as leases.heartbeat = 10s"""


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


class BrowserCommand(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    transport: Literal["stdio"] = "stdio"
    """Start Playwright MCP for each run and talk to it over stdin and stdout"""

    command: str = "npx"
    """The program that starts Playwright MCP"""

    args: tuple[str, ...] = (
        "-y",
        "@playwright/mcp@0.0.85",
        "--headless",
        "--isolated",
        "--snapshot-mode",
        "none",
        "--config",
        str(_ROOT_PATH / "playwright-mcp.json"),
    )
    """Playwright MCP's arguments, which pick the browser it drives, such as
    --cdp-endpoint for a Chrome that is already running"""

    navigation_retry_s: float = Field(default=1, gt=0)
    """How long to wait before running a navigation again that the previous failed
    one's error page interrupted"""


class BrowserServer(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    transport: Literal["streamable_http"]
    """Connect to a Playwright MCP server that is already running, such as one on the
    machine whose browser it drives"""

    url: str
    """The server's MCP endpoint, such as http://browser-host:8931/mcp"""

    navigation_retry_s: float = Field(default=1, gt=0)
    """How long to wait before running a navigation again that the previous failed
    one's error page interrupted"""


class BrowserSandbox(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    transport: Literal["e2b"]
    """Start a Chromium sandbox on E2B for each run and drive it over CDP from a
    Playwright MCP started for the run"""

    command: str = "npx"
    """The program that starts Playwright MCP"""

    args: tuple[str, ...] = (
        "-y",
        "@playwright/mcp@0.0.85",
        "--snapshot-mode",
        "none",
        "--config",
        str(_ROOT_PATH / "playwright-mcp.json"),
    )
    """Playwright MCP's arguments; the sandbox's CDP endpoint and token reach it
    through its environment"""

    navigation_retry_s: float = Field(default=1, gt=0)
    """How long to wait before running a navigation again that the previous failed
    one's error page interrupted"""


class SandboxSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    domain: str = "e2b.app"
    """The E2B domain, whose API is api.<domain>; a self-hosted E2B sets its own"""

    template: str = "zumi-code"
    """The E2B template a run's code sandbox starts from"""

    browser_template: str = "zumi-browser"
    """The E2B template a run's browser sandbox starts from"""

    extract_template: str = "zumi-extract"
    """The E2B template a run reads documents and renders JavaScript pages in"""

    draw_template: str = "zumi-draw"
    """The E2B template a run draws its draw.io diagrams in"""

    visuals_template: str = "zumi-visuals"
    """The E2B template a run draws plots and maths animations in"""

    lean_template: str = "zumi-lean"
    """The E2B template a run's Lean sandboxes, which build and check proofs, start
    from"""

    lean_memory_mb: int = Field(default=4096, gt=0)
    """Memory a Lean sandbox gets, which loading Mathlib needs a few GB of"""

    lean_max_olean_bytes: int = Field(default=64_000_000, gt=0)
    """The largest built proof the harness takes from the Lean sandbox that built it"""

    lean_max_output_chars: int = Field(default=20_000, gt=0)
    """How much of Lean's output and reasons a failed check gives the model, the
    longest theorem list a pass gives it, and Lean's print width"""

    lean_max_print_steps: int = Field(default=50_000, gt=0)
    """Most steps Lean may take to print one statement, past which it leaves parts
    out (⋯) and the check fails"""

    lean_max_declarations_bytes: int = Field(default=10_000_000, gt=0)
    """The most the harness reads of the check sandbox's list of a proof's
    declarations"""

    timeout_s: int = Field(default=1800, gt=0)
    """E2B kills a sandbox this long after it starts, in case the harness never
    does"""

    command_timeout_s: int = Field(default=300, gt=0)
    """Longest one command in a sandbox may run"""

    internet: bool = False
    """Whether a sandbox may reach public addresses; private, internal and reserved
    ones stay blocked, and without it a sandbox reaches nothing"""


class E2BBrowser(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    browser: BrowserSandbox
    """The Playwright MCP that drives the sandbox's Chromium"""

    sandbox: SandboxSettings
    """The settings the browser sandbox starts with"""

    api_key: SecretStr
    """The E2B team's key, which starts and stops the sandbox"""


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


class WikiSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    dir: Path = Path(tempfile.gettempdir()) / "zumi-harness-wiki"
    """Where each run keeps its checkout of its user's wiki and its search index while
    it lasts"""

    branch: str = "main"
    """The branch of a user's wiki repo that runs read and push to"""

    author_name: str = "Research agent"
    """The author and committer name of every commit the research agent makes"""

    author_email: str = "research-agent@zumi.invalid"
    """The author and committer email of every commit the research agent makes"""

    commit_message: str = "Research agent edits"
    """The message of the commit that holds a run's wiki edits"""

    lfs_patterns: tuple[str, ...] = (
        "*.png",
        "*.jpg",
        "*.jpeg",
        "*.gif",
        "*.webp",
        "*.mp4",
        "*.mov",
        "*.webm",
        "*.pdf",
    )
    """The files a new wiki repo keeps in Git LFS, such as images and videos"""

    max_media_bytes: int = Field(default=5_000_000, gt=0)
    """Largest Git LFS image of the wiki a run downloads to open with read_file"""

    git_env: tuple[str, ...] = ()
    """The harness's environment variables git and git-lfs get besides PATH, HOME and
    LANG, such as HTTPS_PROXY, NO_PROXY or SSL_CERT_FILE"""

    git_timeout_s: float = Field(default=60, gt=0)
    """Longest wait for one git command"""

    max_push_attempts: int = Field(default=5, ge=1)
    """Most times a run pushes its edits, rebasing them on the edits that landed
    meanwhile after each rejected push"""

    max_save_repairs: int = Field(default=2, ge=0)
    """Most times a research call is sent back to fix the pages that fail a check of
    the save before the save fails"""

    search_limit: int = Field(default=10, gt=0)
    """Most pages one wiki search returns"""

    notes_max_chars: int = Field(default=100000, gt=0)
    """Most characters of the pages a research call wrote that its notes show; each page
    past it shows as None"""

    merge_family: Family = "openai"
    """Model family of the model that redoes a run's edit on a page another edit
    changed on the same lines"""

    merge_model: str = "gpt-6-luna"
    """The model that redoes a run's edit on a page another edit changed on the same
    lines; one [models] offers"""

    writer_family: Family = "openai"
    """Model family of the model that writes each section of a note from the lines its
    plan gives it"""

    writer_model: str = "gpt-6-luna"
    """The model that writes each section of a note; one [models] offers"""

    writer_max_tokens: int = Field(default=8_000, gt=0)
    """Most tokens the writer may write for one section, reasoning included"""

    max_section_chars: int = Field(default=20_000, gt=0)
    """Most characters of snapshot lines one section of a note's plan may rest on"""

    max_section_failures: int = Field(default=3, gt=0)
    """Most times the writer may fail one section of a note's plan before the section
    waits for a new plan"""

    writer_note_chars: int = Field(default=20_000, gt=0)
    """Most characters of the page so far the writer is given, from its end"""

    @field_validator("dir")
    @classmethod
    def _from_app_folder(cls, path: Path) -> Path:
        """Reads a relative path from the app folder"""
        return path if path.is_absolute() else _ROOT_PATH / path


class SourcesSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    fetch_timeout_s: float = Field(default=30, gt=0)
    """Longest wait for one source's download, redirects included"""

    max_bytes: int = Field(default=50_000_000, gt=0)
    """Largest file a source may be; a bigger one is refused"""

    user_agent: str = "Mozilla/5.0 (compatible; zumi-research-agent)"
    """The User-Agent the research agent fetches sources with"""

    page_chars: int = Field(default=20_000, gt=0)
    """Most characters of a source's text one fetch_source or reuse_source answer
    shows: one page; a longer source is shown as its pages' notes"""

    note_family: Family = "glm"
    """Model family of the model that notes each page of a long source"""

    note_model: str = "glm-5.3"
    """The model that notes each page of a long source; one [models] offers"""

    note_max_tokens: int = Field(default=2_000, gt=0)
    """Most tokens the note model may write for one page"""

    max_concurrent_notes: int = Field(default=4, gt=0)
    """Most pages of one source noted at once"""

    max_noted_pages: int = Field(default=20, gt=0)
    """Most pages of one source noted, its first; the rest are listed with no note"""

    max_listed_pages: int = Field(default=100, gt=0)
    """Most pages of one source a page list shows, its first"""

    passage_chars: int = Field(default=1_000, gt=0)
    """Most characters of one passage search_source shows"""

    search_results: int = Field(default=5, gt=0)
    """Most passages one search_source answer shows"""

    split_chars: int = Field(default=10_000, gt=0)
    """Longest piece of a paragraph pySBD splits into sentences at once; a longer
    paragraph is cut at spaces into pieces this long first, since pySBD's time grows
    with the square of a paragraph's sentences"""

    render_timeout_s: int = Field(default=60, gt=0)
    """Longest the sandbox's browser may take to render a page that needs
    JavaScript"""

    render_budget_s: int = Field(default=10, gt=0)
    """How long, in the page's own time, Chromium lets a page's scripts run before it
    reads the page"""

    pdf_timeout_s: int = Field(default=900, gt=0)
    """Longest Docling may take to read one PDF or Word document in the sandbox"""

    pdf_formulas: bool = True
    """Whether Docling reads a PDF's formulas into LaTeX, which is slower"""

    transcript_languages: tuple[str, ...] = ("en",)
    """The caption languages to prefer for a video, best first; another is taken
    when none of them exists"""

    video_url: str = "https://www.youtube.com/watch?v="
    """The address of a YouTube video, without its id"""

    embed_url: str = "https://www.youtube-nocookie.com/embed/"
    """The address a note's video part plays a YouTube video from, without its id"""

    oembed_url: str = "https://www.youtube.com/oembed"
    """YouTube's oEmbed endpoint, which answers only for a video that exists and may
    be embedded"""

    commons_url: str = "https://commons.wikimedia.org/w/api.php"
    """Wikimedia Commons' API, which finds and describes its files"""

    openverse_url: str = "https://api.openverse.org/v1/images/"
    """Openverse's image API, which finds and describes openly licensed images"""

    image_results: int = Field(default=10, gt=0)
    """Most images one search of an image library lists"""

    max_video_parts: int = Field(default=5, gt=0)
    """Most video parts one page may add in a run"""

    upload_max_bytes: int = Field(default=20_000_000, gt=0)
    """Largest file the user may upload for the research agent to read"""

    upload_max_pages: int = Field(default=300, gt=0)
    """Most pages a PDF the user uploads may have"""


class PicturesSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_bytes: int = Field(default=3_000_000, gt=0)
    """Largest picture the user may attach for the agents to look at"""

    max_shown: int = Field(default=10, gt=0)
    """Most pictures an agent's model is shown at once, the newest first"""


class VisualsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    render_timeout_s: int = Field(default=300, gt=0)
    """Longest the sandbox may take to draw one plot or scene"""

    max_bytes: int = Field(default=20_000_000, gt=0)
    """Largest plot or animation the research agent may save to the wiki"""

    max_scene_s: float = Field(default=60, gt=0)
    """Longest a maths animation may last"""


class MathsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    timeout_s: float = Field(default=10, gt=0)
    """Longest MathJax may take to render the maths one save adds or one scene holds;
    its process is killed then, and the maths fails"""

    max_chars: int = Field(default=4000, gt=0)
    """Longest one piece of maths may be; a longer one fails without being rendered"""

    max_per_page: int = Field(default=200, gt=0)
    """Most pieces of maths one page may add in a save, or one scene hold; past it the
    page or scene fails without being rendered"""


class SourceRefreshSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    first_check_days: int = Field(default=7, gt=0)
    """Days from the run that first cited a source to its first check, half the wait
    after a first check that finds it unchanged"""

    max_check_days: int = Field(default=180, gt=0)
    """Most days between two checks of a source that keeps not changing"""

    daily_repair_tokens: int = Field(default=200_000, ge=0)
    """Most model tokens one user's refresh runs may use in a UTC day; past it, the
    claims a changed source no longer supports wait for the next day"""

    max_repairs: int = Field(default=2, ge=0)
    """Most times a refresh run sends the model back to fix the claims still citing
    an old snapshot on pages it may change"""

    max_refresh_retries: int = Field(default=3, ge=0)
    """Most times one user's refresh of a changed source is sent again, once a day
    from the next midnight UTC, while no refresh run finished it"""


class ResearchSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    uncited_keep_days: int = Field(default=7, ge=0)
    """Days an uncited read is kept after its run ended"""


class CompletionGateSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_cited_lines: int = Field(default=3, gt=0)
    """Most snapshot lines one citation may name"""

    max_repairs: int = Field(default=2, ge=0)
    """Most times a research call is sent back to fix the claims that fail the gate
    before they are marked unverified"""

    max_concurrent_checks: int = Field(default=4, gt=0)
    """Most support checks one answer runs at once"""

    max_claims: int = Field(default=200, gt=0)
    """Most claims an answer may hold to be checked; a longer one is sent back to
    shorten, or else shown with every claim marked unverified"""

    max_answer_chars: int = Field(default=40_000, gt=0)
    """Most characters an answer may hold to be split into claims and checked; a
    longer one is sent back to shorten, or else shown marked unverified after a
    paragraph saying none of it is verified"""

    support_family: Family = "glm"
    """Model family of the model that checks whether the lines a claim cites support
    it"""

    support_model: str = "glm-5.3"
    """The model that checks whether the lines a claim cites support it; one [models]
    offers"""

    support_max_tokens: int = Field(default=4_000, gt=0)
    """Most tokens one support check may write, its reasoning included; a verdict cut
    there fails support_unchecked"""


class CrossrefSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: HttpUrl = HttpUrl("https://api.crossref.org/")
    """Crossref's REST API, which the completion gate asks whether a cited DOI is
    retracted"""

    timeout_s: float = Field(default=10, gt=0)
    """Most seconds one lookup of a DOI may take, from asking to the whole answer read"""

    max_connections: int = Field(default=4, gt=0)
    """Most lookups that run at once; the rest wait"""

    retraction_types: tuple[str, ...] = (
        "retraction",
        "partial_retraction",
        "withdrawal",
        "removal",
    )
    """The types of update, in a work's updated-by, that make it retracted"""


class DeepResearchSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_rounds: int = Field(default=3, ge=1)
    """Most rounds deep research takes on its plan before its report is checked"""

    resume_within_s: float = Field(default=14400, gt=0)
    """A taken-over run on a deep research thread started this recently resumes, in
    place of [runs] resume_within_s; an older one ends as a timeout"""

    max_plan_refusals: int = Field(default=3, ge=0)
    """Most times a research call sends a proposed plan back to the model; the next
    plan that fails its checks ends the research with no plan"""

    max_report_chars: int = Field(default=20000, ge=1)
    """Most characters of a deep research report Zumi is shown when told of it or
    checking it; a longer one is cut there; less than [completion_gate]
    max_answer_chars"""

    grader: str | None = None
    """The name of the [[judges]] table that grades each deep research report against
    its rubric once the completion gate let it through; none leaves reports
    ungraded"""

    max_grades: int = Field(default=3, ge=1)
    """Most times the grader grades one report; the report is sent back after each
    grade but the last that finds a rubric item missing"""

    max_s: float = Field(default=1800, gt=0)
    """Most seconds one deep research job researches, counted from when the user
    starts its plan; past it, the job stops researching and writes its report"""

    max_subagents: int = Field(default=5, ge=1)
    """Most researcher subagents one deep research job starts, one per sub-question;
    a plan has at most this many sub-questions"""

    subagent_max_searches: int = Field(default=10, ge=0)
    """Most web_search calls one researcher subagent makes"""

    subagent_max_page_reads: int = Field(default=15, ge=0)
    """Most fetch_source and browser_navigate calls one researcher subagent makes,
    each later part of a long source counted"""


class QuickResearchSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_searches: int = Field(default=3, ge=0)
    """Most web_search calls answering one question"""

    max_page_reads: int = Field(default=5, ge=0)
    """Most fetch_source and browser_navigate calls answering one question, each
    later part of a long source counted"""

    max_s: float = Field(default=120, gt=0)
    """Most seconds the research agent researches one question; past it, the agent
    answers from what it has"""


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


class ResultPrice(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    included: int = Field(ge=0)
    """The results a call's price covers"""

    per_result: Decimal = Field(ge=0)
    """The price of each result more"""


class SandboxPrice(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    per_vcpu_s: Decimal = Field(gt=0)
    """The price of one vCPU for a second"""

    per_gib_s: Decimal = Field(gt=0)
    """The price of one GiB of memory for a second"""


class SpendSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    """The currency of every price and limit here, by its ISO 4217 code"""

    run_limit: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    """The most one run of a user who set no limit of their own may cost: at it,
    research stops and Zumi answers without more tool calls"""

    daily_limit: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    """The most the runs of a user who set no limit of their own may spend in a UTC day:
    at it, nothing new starts, and research running stops"""

    prices: dict[str, ModelPrice] = {}
    """Each model's price, by its name in [models]"""

    tool_prices: dict[str, Decimal] = {}
    """The price of a tool call each provider answers, by the provider the call names,
    such as brave; 0 for a free one"""

    result_prices: dict[str, ResultPrice] = {}
    """What the results a call's price doesn't cover cost, by the providers that charge
    for them"""

    sandbox: SandboxPrice | None = None
    """What an E2B sandbox costs while it runs"""


class ExperimentSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    timeout_s: int = Field(default=300, gt=0)
    """Most seconds an experiment's script may run"""

    max_code_bytes: int = Field(default=200_000, gt=0)
    """Most bytes of code one experiment may hold, its files together"""

    max_output_chars: int = Field(default=20_000, gt=0)
    """Most characters of what a run printed that its log keeps, its last ones, and
    that the editor's stream of it holds unsent"""

    max_metrics_bytes: int = Field(default=10_000, gt=0)
    """Most bytes of metrics.json a run reads"""

    metrics_timeout_s: int = Field(default=30, gt=0)
    """Most seconds reading a run's metrics.json may take"""

    folder: str = "/tmp/zumi-experiments"
    """The sandbox folder that holds each run's code, in a folder of the run's own"""

    max_running: int = Field(default=8, gt=0)
    """Most experiments this process runs at once, each in a sandbox of its own"""

    max_running_per_user: int = Field(default=2, gt=0)
    """Most experiments one user runs at once in this process, from the editor and
    runs together"""

    max_running_per_run: int = Field(default=3, gt=0)
    """Most experiments one run runs at once"""

    retry_after_s: int = Field(default=5, gt=0)
    """The Retry-After an editor run refused at max_running or max_running_per_user
    gets"""


class DiagramSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    render_timeout_s: int = Field(default=120, gt=0)
    """Longest one drawing or Graphviz layout may take in the sandbox"""

    max_bytes: int = Field(default=5_000_000, gt=0)
    """Largest drawing, its picture included, the sandbox may hand back"""

    max_renders: int = Field(default=4, gt=0)
    """Most drawings the drawer may render for one diagram before the fallbacks
    take over"""

    max_questions: int = Field(default=2, ge=0)
    """Most questions the drawer may ask about one diagram's spec in a run, after
    which it draws its best reading"""


class SummarizationSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    trigger_tokens: int = Field(default=100_000, gt=0)
    """Tokens a thread holds before it is summarised"""

    keep_messages: int = Field(default=20, gt=0)
    """The latest messages a summary leaves as they are"""


class LearnerSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    tag_family: Family = "glm"
    """Model family of the model that names a message's topics"""

    tag_model: str = "glm-5.3"
    """The model that names a message's topics; one [models] offers"""

    tag_max_tokens: int = Field(default=2_000, gt=0)
    """Most tokens the topic model may write for one message"""

    max_topics: int = Field(default=5, gt=0)
    """Most topics one message is tagged with"""

    max_listed_topics: int = Field(default=500, gt=0)
    """Most of the user's topics the topic model is shown and the levels endpoint
    lists"""

    known_retrievability: float = Field(default=0.9, gt=0, lt=1)
    """FSRS's chance the user still recalls a topic below which a known topic is
    fading, and the retention its schedule aims for"""

    repeat_gap_days: float = Field(default=14, gt=0)
    """Days since a topic was last seen after which asking it again gets a recap"""

    max_log: int = Field(default=20, gt=0)
    """Most seen entries and repeats kept per topic, the latest"""


class QuizSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    max_questions: int = Field(default=10, gt=0)
    """Most questions one quiz may hold"""

    pass_share: float = Field(default=0.8, gt=0, le=1)
    """Share of a quiz's questions answered right at which it passes"""

    mark_family: Family = "glm"
    """Model family of the model that marks an open answer against its reference"""

    mark_model: str = "glm-5.3"
    """The model that marks an open answer against its reference; one [models]
    offers"""

    mark_max_tokens: int = Field(default=2_000, gt=0)
    """Most tokens the marking model may write for one answer"""


class ApprovalSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    expires_after: timedelta = Field(default=timedelta(hours=24), gt=timedelta())
    """How long an action waits for the user before it is given up"""

    check_family: Family = "glm"
    """Model family of the model that judges whether an action runs without asking"""

    check_model: str = "glm-5.3"
    """The model that judges an action; one [models] offers"""

    check_max_tokens: int = Field(default=2_000, gt=0)
    """Most tokens that model may write for one action"""


class MemorySettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    url: str | None = None
    """Hindsight's API, such as http://127.0.0.1:8890; the agents remember nothing
    across chats when it is not set"""

    model: str = "glm-5.3"
    """The model Hindsight runs on, its HINDSIGHT_API_LLM_MODEL, which needs a price in
    [spend.prices]"""

    timeout_s: float = Field(default=10, gt=0)
    """Longest one recall may take, with all its calls to Hindsight, and longest the
    app waits as it stops for the retains still going on"""

    retain_timeout_s: float = Field(default=120, gt=0)
    """Longest one retain, which no turn waits for, may take with all its calls to
    Hindsight"""

    count_every_s: float = Field(default=5, ge=1)
    """Seconds between two counts of what Hindsight's model did for a user, while
    Hindsight still works on what it kept"""

    recall_budget: Literal["low", "mid", "high"] = "low"
    """How much searching Hindsight does to recall the memories that match a message"""

    recall_max_tokens: int = Field(default=1024, gt=0)
    """Most tokens of memories recalled for one message"""


class EvalsSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    experiment: str = "zumi"
    """The MLflow experiment that holds every run's trace, real and eval"""

    review_queue: str = "failures"
    """The MLflow review queue that gets each trace with false feedback, such as a
    thumbs-down or a failed check"""

    max_comment_chars: int = Field(default=2_000, gt=0)
    """Most characters a user's comment on an answer may hold"""

    mlflow_timeout_s: int = Field(default=5, gt=0)
    """Seconds MLflow waits for its server to answer one request"""

    mlflow_retries: int = Field(default=0, ge=0)
    """Times MLflow tries a failed request to its server again"""

    mlflow_workers: int = Field(default=2, gt=0)
    """Threads that send ended runs' traces to review, apart from the runs"""

    shutdown_grace_s: float = Field(default=5, ge=0)
    """Longest the app waits as it stops for those threads and the queued traces"""

    reconnect_s: float = Field(default=30, gt=0)
    """Seconds between asking MLflow again while it doesn't answer"""

    dataset: str = "research-cases"
    """The MLflow evaluation dataset that holds the test cases"""

    draft_max_tokens: int = Field(default=4_000, gt=0)
    """Most tokens the drafting model writes for one case"""

    trace_wait_s: float = Field(default=60, gt=0)
    """Longest an eval command waits for a run's trace to reach MLflow"""

    run_timeout_s: float = Field(default=1_800, gt=0)
    """Longest an eval command waits for one run to finish"""

    trials: int = Field(default=3, gt=0)
    """Times the gate runs each case"""

    case_pass_percent: float = Field(default=66, ge=0, le=100)
    """A case passes when at least this percent of its trials pass; 66 passes 2 of
    3"""

    gate_max_regressed_percent: float = Field(default=0, ge=0, le=100)
    """The gate fails when more than this percent of the cases that passed at the last
    gate run now fail; 0 fails it on any"""

    calibration_agreement_percent: float = Field(default=90, ge=0, le=100)
    """A judge is calibrated when it agrees with at least this percent of the user's
    labels"""

    calibration_min_labels: int = Field(default=50, gt=0)
    """Fewest labels a judge is calibrated on"""


class JudgeSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str = Field(pattern=r"^[a-z][a-z_]*$")
    """Judge name, such as answered or deep_research_grader; an eval judge's names its
    prompt file in src/evals/prompts, its registered MLflow judge and its MLflow AI
    Gateway endpoint"""

    agent: str | None = None
    """The agent whose answers it grades inside its runs, such as sothoth for the deep
    research grader; none for an eval judge, which grades every agent's answers in
    the eval workflows and online on EVALS_MODEL_NAME"""

    family: Family | None = None
    """Model family a judge of an agent runs on, never that agent's family; none for
    an eval judge"""

    model: str | None = None
    """Exact model a judge of an agent runs on, such as glm-5.3, one [models] offers;
    none for an eval judge"""

    sample_rate: float | None = Field(default=None, gt=0, le=1)
    """Share of real runs' traces the MLflow server grades with an eval judge once it
    is live; none for a judge only the eval workflows use"""

    @model_validator(mode="after")
    def _only_a_judge_of_an_agent_names_a_model(self) -> Self:
        """Refuses a judge of an agent without a family and model, and an eval judge
        with either"""
        if self.agent is not None and (self.family is None or self.model is None):
            raise ValueError(
                f"judge {self.name} judges {self.agent} but names no family and model"
            )
        if self.agent is None and (self.family is not None or self.model is not None):
            raise ValueError(
                f"judge {self.name} is an eval judge, which runs on EVALS_MODEL_NAME and takes no family or model"
            )
        return self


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

    agent_runtime: AgentRuntimeSettings = Field(default_factory=AgentRuntimeSettings)
    """The agent runtime, which keeps runs and checkpoints in the harness's database"""

    runs: RunSettings = Field(default_factory=RunSettings)
    """How processes keep their runs alive and take over those of stopped ones"""

    auth: AuthSettings = Field(default_factory=AuthSettings)
    """How callers' Keycloak tokens are checked"""

    browser: BrowserCommand | BrowserServer | BrowserSandbox = Field(
        default_factory=BrowserCommand, discriminator="transport"
    )
    """How the agents reach Playwright MCP, which drives their browser"""

    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    """The E2B sandboxes runs execute code and browse in"""

    mcp: McpSettings = Field(default_factory=McpSettings)
    """The Zumi API's MCP server, which holds the tools that need credentials, such as
    web search, and the user's own tools"""

    zumi_api: ZumiApiSettings = Field(default_factory=ZumiApiSettings)
    """How the harness registers runs at the Zumi API"""

    nats: NatsSettings = Field(default_factory=NatsSettings)
    """NATS JetStream, which carries the messages to other services"""

    summarization: SummarizationSettings = Field(default_factory=SummarizationSettings)
    """When a thread is summarised"""

    wiki: WikiSettings = Field(default_factory=WikiSettings)
    """Where runs keep their checkouts of each user's wiki and how they save it"""

    sources: SourcesSettings = Field(default_factory=SourcesSettings)
    """How the research agent fetches and reads its sources"""

    pictures: PicturesSettings = Field(default_factory=PicturesSettings)
    """How the agents look at the pictures the user attaches"""

    visuals: VisualsSettings = Field(default_factory=VisualsSettings)
    """How the research agent draws plots and maths animations"""

    maths: MathsSettings = Field(default_factory=MathsSettings)
    """How the maths a run writes is checked"""

    completion_gate: CompletionGateSettings = Field(
        default_factory=CompletionGateSettings
    )
    """How the research agent's answers are checked before the user sees them"""

    memory: MemorySettings = Field(default_factory=MemorySettings)
    """Hindsight, which keeps what the user says about themselves across chats"""

    learner: LearnerSettings = Field(default_factory=LearnerSettings)
    """What the user knows, per topic, which shapes the research agent's answers"""

    quiz: QuizSettings = Field(default_factory=QuizSettings)
    """How quizzes and check questions are built and marked"""

    approvals: ApprovalSettings = Field(default_factory=ApprovalSettings)
    """How Zumi asks the user before it changes something"""

    deep_research: DeepResearchSettings = Field(default_factory=DeepResearchSettings)
    """How deep research runs its plan"""

    quick_research: QuickResearchSettings = Field(default_factory=QuickResearchSettings)
    """How far quick research goes on one question"""

    spend: SpendSettings = Field(default_factory=SpendSettings)
    """What each model costs and how much one user may spend a day"""

    crossref: CrossrefSettings = Field(default_factory=CrossrefSettings)
    """Where the completion gate looks up whether a cited DOI is retracted"""

    experiments: ExperimentSettings = Field(default_factory=ExperimentSettings)
    """How long the research agent's experiments may run and how much of them is
    logged"""

    diagrams: DiagramSettings = Field(default_factory=DiagramSettings)
    """How the research agent's drawer draws diagrams"""

    research: ResearchSettings = Field(default_factory=ResearchSettings)
    """How long uncited reads are kept"""

    source_refresh: SourceRefreshSettings = Field(default_factory=SourceRefreshSettings)
    """How often cited sources are checked, and the model budget for fixing the notes
    of those that changed"""

    evals: EvalsSettings = Field(default_factory=EvalsSettings)
    """Where runs are traced in MLflow"""

    models: dict[Family, tuple[str, ...]] = {}
    """The models agents can run on, by family, read from config.toml's [models]"""

    agents: tuple[AgentSettings, ...] = ()
    """Every agent the app builds, read from config.toml's [[agents]] tables"""

    judges: tuple[JudgeSettings, ...] = ()
    """Every judge that grades the agents' answers, read from config.toml's [[judges]]
    tables"""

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

    evals_keycloak_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "EVALS_KEYCLOAK_CLIENT_ID", "evals_keycloak_client_id"
        ),
    )
    """The Keycloak client the eval commands sign in to the harness as"""

    evals_keycloak_client_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "EVALS_KEYCLOAK_CLIENT_SECRET", "evals_keycloak_client_secret"
        ),
    )
    """That client's secret"""

    evals_keycloak_token_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "EVALS_KEYCLOAK_TOKEN_URL", "evals_keycloak_token_url"
        ),
    )
    """Keycloak's token endpoint the eval commands get tokens from; [auth] token_url
    when unset"""

    evals_harness_url: HttpUrl = Field(
        default=HttpUrl("http://127.0.0.1:8300"),
        validation_alias=AliasChoices("EVALS_HARNESS_URL", "evals_harness_url"),
    )
    """The harness the eval commands ask, as the eval user"""

    evals_model_base_url: HttpUrl | None = Field(
        default=None,
        validation_alias=AliasChoices("EVALS_MODEL_BASE_URL", "evals_model_base_url"),
    )
    """The OpenAI-compatible endpoint the eval judges and the case drafter call"""

    evals_model_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("EVALS_MODEL_API_KEY", "evals_model_api_key"),
    )
    """Its key"""

    evals_model_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("EVALS_MODEL_NAME", "evals_model_name"),
    )
    """The model the eval judges and the case drafter run on there"""

    mlflow_tracking_uri: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MLFLOW_TRACKING_URI", "mlflow_tracking_uri"),
    )
    """The MLflow server every run is traced to; none traces nothing"""

    e2b_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("E2B_API_KEY", "e2b_api_key")
    )
    """The E2B team's key, which starts and stops sandboxes"""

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
    def _browser_sandbox_has_e2b_key(self) -> Self:
        """Refuses a browser on E2B without the key that starts it"""
        if isinstance(self.browser, BrowserSandbox) and self.e2b_api_key is None:
            raise ValueError("browser.transport is e2b but E2B_API_KEY is not set")
        return self

    @model_validator(mode="after")
    def _report_cut_under_gate_limit(self) -> Self:
        """Refuses a deep research report cap that isn't below the completion gate's
        answer limit"""
        if self.deep_research.max_report_chars >= self.completion_gate.max_answer_chars:
            raise ValueError(
                "deep_research.max_report_chars must be less than "
                "completion_gate.max_answer_chars"
            )
        return self

    @property
    def browser_connection(self) -> BrowserCommand | BrowserServer | E2BBrowser:
        """How the agents reach Playwright MCP; a browser on E2B comes with the sandbox
        settings and key that start it"""
        if isinstance(self.browser, BrowserSandbox):
            if self.e2b_api_key is None:
                raise ValueError("browser.transport is e2b but E2B_API_KEY is not set")
            return E2BBrowser(
                browser=self.browser, sandbox=self.sandbox, api_key=self.e2b_api_key
            )
        return self.browser

    @model_validator(mode="after")
    def _agents_run_offered_models(self) -> Self:
        """Refuses an agent, the wiki's merge or writer model, the completion gate's
        support model, the page note model, the topic tagger, the quiz marker or the
        approval checker on a model [models] does not offer"""
        for agent in self.agents:
            if agent.model not in self.models.get(agent.family, ()):
                raise ValueError(
                    f"{agent.name} runs {agent.family} {agent.model}, which [models] does not offer"
                )
        if self.wiki.merge_model not in self.models.get(self.wiki.merge_family, ()):
            raise ValueError(
                f"wiki merges run {self.wiki.merge_family} {self.wiki.merge_model}, which [models] does not offer"
            )
        gate = self.completion_gate
        if gate.support_model not in self.models.get(gate.support_family, ()):
            raise ValueError(
                f"support checks run {gate.support_family} {gate.support_model}, which [models] does not offer"
            )
        if self.sources.note_model not in self.models.get(self.sources.note_family, ()):
            raise ValueError(
                f"page notes run {self.sources.note_family} {self.sources.note_model}, which [models] does not offer"
            )
        if self.wiki.writer_model not in self.models.get(self.wiki.writer_family, ()):
            raise ValueError(
                f"note sections are written by {self.wiki.writer_family} {self.wiki.writer_model}, which [models] does not offer"
            )
        if self.learner.tag_model not in self.models.get(self.learner.tag_family, ()):
            raise ValueError(
                f"topics are named by {self.learner.tag_family} {self.learner.tag_model}, which [models] does not offer"
            )
        if self.quiz.mark_model not in self.models.get(self.quiz.mark_family, ()):
            raise ValueError(
                f"quiz answers are marked by {self.quiz.mark_family} {self.quiz.mark_model}, which [models] does not offer"
            )
        if self.approvals.check_model not in self.models.get(
            self.approvals.check_family, ()
        ):
            raise ValueError(
                f"actions are checked by {self.approvals.check_family} {self.approvals.check_model}, which [models] does not offer"
            )
        return self

    @model_validator(mode="after")
    def _judges_grade_other_families(self) -> Self:
        """Refuses two judges of one name, a judge of an agent on a model [models] does
        not offer, of an agent no [[agents]] table builds or of that agent's family,
        and a deep research grader that names no judge of sothoth"""
        names = [judge.name for judge in self.judges]
        if len(names) != len(set(names)):
            raise ValueError("two [[judges]] share a name")
        families = {agent.name: agent.family for agent in self.agents}
        for judge in self.judges:
            if judge.agent is None:
                continue
            if judge.model not in self.models.get(judge.family, ()):
                raise ValueError(
                    f"judge {judge.name} runs {judge.family} {judge.model}, which [models] does not offer"
                )
            if judge.agent not in families:
                raise ValueError(
                    f"judge {judge.name} judges {judge.agent}, which no [[agents]] table builds"
                )
            if judge.family == families[judge.agent]:
                raise ValueError(
                    f"judge {judge.name} is a {judge.family} model, the family of an agent it grades"
                )
        if self.deep_research.grader is not None and self.grader is None:
            raise ValueError(
                "deep_research.grader names no [[judges]] table of a judge of sothoth"
            )
        return self

    @model_validator(mode="after")
    def _whatever_costs_has_a_price(self) -> Self:
        """Refuses a model [models] offers that [spend.prices] gives no price, and a
        paid provider [spend.tool_prices] gives none or 0, and a Hindsight model or an
        E2B key without a price"""
        for family, names in self.models.items():
            for name in names:
                if name not in self.spend.prices:
                    raise ValueError(f"{family} {name} has no price in [spend.prices]")
        for provider in PAID_PROVIDERS:
            if not self.spend.tool_prices.get(provider):
                raise ValueError(f"{provider} has no price in [spend.tool_prices]")
        if self.memory.url is not None and self.memory.model not in self.spend.prices:
            raise ValueError(
                f"the memory model {self.memory.model} has no price in [spend.prices]"
            )
        if self.e2b_api_key is not None and self.spend.sandbox is None:
            raise ValueError("E2B_API_KEY is set but [spend.sandbox] has no price")
        return self

    @property
    def grader(self) -> JudgeSettings | None:
        """The judge that grades deep research reports, none when [deep_research]
        grader names no judge of sothoth"""
        return next(
            (
                judge
                for judge in self.judges
                if judge.name == self.deep_research.grader and judge.agent == "sothoth"
            ),
            None,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Get settings instance, singleton per process"""
    return Settings()
