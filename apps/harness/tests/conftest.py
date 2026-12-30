import asyncio
import base64
import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, override
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import jwt
import nats
import openai
import pytest
from agent_runtime import AgentRuntime, RuntimeExited
from cryptography.hazmat.primitives.asymmetric import rsa
from e2b import AsyncSandbox
from fastapi.testclient import TestClient
from hindsight_client import Hindsight
from langchain_core.language_models import BaseChatModel, LangSmithParams
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai.chat_models.base import OpenAIRateLimitError
from mlflow import MlflowClient
from nats.js.errors import NotFoundError
from opentelemetry import trace
from opentelemetry.metrics import _internal as metrics_api
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    MetricsData,
)
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.util._once import Once
from pydantic import Field
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.app.agui.usage import RunUsage
from src.app.container.container import agent_runtime_settings
from src.core.config import NatsSettings, Settings, SpendSettings, get_settings
from src.core.runners.runner import Runner
from src.db import models  # noqa: F401
from src.db.base import Base
from src.db.engine import create_engine as create_async_engine
from src.db.engine import psycopg_url
from src.features.runs.schemas import ModelUsage, ToolUsage
from src.features.sources.service import record_cited_sources
from src.infrastructure import configure_run_traces, shutdown_run_traces
from src.infrastructure.observability import instrumentation, metrics, tracing
from src.shared.outbox.schemas import OutboxMessageRead
from src.shared.outbox.worker import OutboxWorker
from tests.fixtures.local_e2b import LocalE2B

ISSUER = "http://127.0.0.1/realms/zumi"
USER = "4f8e2a6c-1b3d-4c5e-9f7a-2b4c6d8e0a1f"
HARNESS_ACCOUNT = "9c1d7e3a-5b2f-4a6c-8d0e-1f3a5c7e9b2d"
CLIENT_SECRET = "test-harness-secret"
DATABASE_URL = os.environ.get("ZUMI_HARNESS_TEST_DATABASE_URL", "")
HINDSIGHT_URL = os.environ.get("ZUMI_HARNESS_TEST_HINDSIGHT_URL", "")
NATS_URL = os.environ.get("ZUMI_HARNESS_TEST_NATS_URL", "")


class FakeSpanExporter(SpanExporter):
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.spans: list[ReadableSpan] = []

    @override
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    @override
    def shutdown(self) -> None:
        pass


class FakeMetricExporter(MetricExporter):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__()
        self.kwargs = kwargs
        self.batches: list[MetricsData] = []

    @override
    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any
    ) -> MetricExportResult:
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    @override
    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    @override
    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        pass


def pytest_configure(config: pytest.Config) -> None:
    os.environ["ZUMI_HARNESS_OBSERVABILITY__TRACING_ENABLED"] = "false"
    os.environ["ZUMI_HARNESS_OBSERVABILITY__METRICS_ENABLED"] = "false"


def pytest_report_header() -> str:
    """Names the Hindsight the tests call and how it extracts what they retain"""
    if not HINDSIGHT_URL:
        return "hindsight: none, so the tests that need it are skipped"

    async def extraction_mode() -> str:
        bank = f"pytest-header-{uuid4()}"
        async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
            await client.acreate_bank(bank)
            try:
                config = await client.aget_bank_config(bank)
            finally:
                await client.adelete_bank(bank)
        return config["config"]["retain_extraction_mode"]

    try:
        mode = asyncio.run(extraction_mode())
    except OSError:
        return f"hindsight: {HINDSIGHT_URL}, unreachable"
    return f"hindsight: {HINDSIGHT_URL}, retain extraction mode {mode}"


@pytest.fixture
def isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's .env and shell ZUMI_HARNESS_* overrides out of tests"""
    for key in list(os.environ):
        if key.startswith("ZUMI_HARNESS_"):
            monkeypatch.delenv(key)


@pytest.fixture(autouse=True)
def _reset_observability():
    yield
    instrumentation.uninstrument()
    tracing.shutdown_tracing()
    metrics.shutdown_metrics()
    tracing._configured = False
    metrics._configured = False
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE = Once()
    metrics_api._METER_PROVIDER = None
    metrics_api._METER_PROVIDER_SET_ONCE = Once()


@pytest.fixture
def make_settings() -> Callable[..., Settings]:
    """Settings from config.toml with explicit observability overrides, ignoring .env"""

    def factory(**observability: Any) -> Settings:
        defaults = {
            "tracing_enabled": False,
            "metrics_enabled": False,
            "instrumentations": [],
        }
        return Settings(_env_file=None, observability={**defaults, **observability})

    return factory


@pytest.fixture
def span_exporters(monkeypatch: pytest.MonkeyPatch) -> list[FakeSpanExporter]:
    created: list[FakeSpanExporter] = []

    def factory(**kwargs: Any) -> FakeSpanExporter:
        created.append(FakeSpanExporter(**kwargs))
        return created[-1]

    monkeypatch.setattr(tracing, "OTLPSpanExporter", factory)
    return created


@pytest.fixture
def metric_exporters(monkeypatch: pytest.MonkeyPatch) -> list[FakeMetricExporter]:
    created: list[FakeMetricExporter] = []

    def factory(**kwargs: Any) -> FakeMetricExporter:
        created.append(FakeMetricExporter(**kwargs))
        return created[-1]

    monkeypatch.setattr(metrics, "OTLPMetricExporter", factory)
    return created


@pytest.fixture(autouse=True)
def _isolated_settings(
    isolate_env: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Keeps the developer's .env and ZUMI_HARNESS_* variables out of tests"""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    shutdown_run_traces(0)


@pytest.fixture(scope="session")
def mlflow_store(tmp_path_factory: pytest.TempPathFactory) -> str:
    """A tracking URI of an MLflow store in a SQLite file, shared by the session"""
    return f"sqlite:///{tmp_path_factory.mktemp('mlflow') / 'mlflow.db'}"


def _traced_at_once(settings: Settings) -> None:
    """Configures run traces and waits until MLflow answered"""
    connecting = configure_run_traces(settings)
    if connecting is not None:
        connecting.join()


@pytest.fixture
def traced_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Has the app trace runs from its start, rather than once MLflow answers"""
    monkeypatch.setattr("src.app.app.configure_run_traces", _traced_at_once)


@pytest.fixture
def mlflow_experiment(
    mlflow_store: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    traced_at_once: None,
) -> str:
    """An MLflow experiment of the test's own in mlflow_store, keeping its artifacts in
    tmp_path, which the app's settings trace runs to"""
    experiment = f"test-{uuid4().hex[:8]}"
    MlflowClient(mlflow_store).create_experiment(
        experiment, artifact_location=tmp_path.as_uri()
    )
    monkeypatch.setenv("MLFLOW_TRACKING_URI", mlflow_store)
    monkeypatch.setenv("ZUMI_HARNESS_EVALS__EXPERIMENT", experiment)
    get_settings.cache_clear()
    return experiment


@pytest.fixture(autouse=True)
def _outside_any_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps the GIT_* variables of a git command running the tests, such as
    GIT_DIR under git rebase --exec, out of the git commands tests run"""
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)


async def unbilled(seconds: float, vcpus: int, memory_mb: int) -> None:
    """Counts no sandbox"""


def with_usage(reply: AIMessage) -> AIMessage:
    """reply reporting its usage as a provider does, no tokens when its script gives
    none"""
    if reply.usage_metadata is not None:
        return reply
    none = UsageMetadata(input_tokens=0, output_tokens=0, total_tokens=0)
    return reply.model_copy(update={"usage_metadata": none})


class ScriptedChatModel(BaseChatModel):
    replies: list[AIMessage]
    ls_model_name: str = "gpt-6-luna"
    requests: list[list[BaseMessage]] = Field(default_factory=list)
    offered_tools: list[set[str]] = Field(default_factory=list)
    tool_descriptions: dict[str, str] = Field(default_factory=dict)

    @property
    @override
    def _llm_type(self) -> str:
        return "scripted"

    @override
    def _get_ls_params(
        self, stop: list[str] | None = None, **kwargs: Any
    ) -> LangSmithParams:
        return LangSmithParams(ls_provider="openai", ls_model_name=self.ls_model_name)

    @override
    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable:
        functions = [convert_to_openai_tool(tool)["function"] for tool in tools]
        self.offered_tools.append({function["name"] for function in functions})
        self.tool_descriptions.update(
            {
                function["name"]: function.get("description", "")
                for function in functions
            }
        )
        return self

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.requests.append(messages)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=with_usage(reply),
                    generation_info={
                        "normalized_finish_reason": "tool_call"
                        if reply.tool_calls
                        else "stop"
                    },
                )
            ]
        )

    @override
    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        reply = self._generate(messages, stop, run_manager, **kwargs).generations[0]
        assert isinstance(reply.message, AIMessage)
        message = with_usage(reply.message)
        yield ChatGenerationChunk(
            generation_info=reply.generation_info,
            message=AIMessageChunk(
                content=message.content,
                response_metadata=message.response_metadata,
                usage_metadata=message.usage_metadata,
                tool_call_chunks=[
                    tool_call_chunk(
                        name=call["name"],
                        args=json.dumps(call["args"]),
                        id=call["id"],
                        index=index,
                    )
                    for index, call in enumerate(message.tool_calls)
                ],
            ),
        )


def rate_limited() -> OpenAIRateLimitError:
    """The error OpenAI's rate limit raises"""
    return OpenAIRateLimitError(
        "Rate limit reached",
        response=httpx.Response(
            429, request=httpx.Request("POST", "https://api.openai.com")
        ),
        body=None,
    )


def timed_out() -> openai.APITimeoutError:
    """The error a request to OpenAI that timed out raises"""
    return openai.APITimeoutError(
        request=httpx.Request("POST", "https://api.openai.com")
    )


class FailingChatModel(ScriptedChatModel):
    failing: set[int]
    error: Callable[[], Exception] = rate_limited
    calls: int = 0

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Fails the calls whose number, from 1, is in failing with error, and answers
        the others as ScriptedChatModel does"""
        self.calls += 1
        if self.calls in self.failing:
            raise self.error()
        return super()._generate(messages, stop, run_manager, **kwargs)


class KeptUsage(RunUsage):
    def __init__(
        self, spend: SpendSettings, spent_before: Decimal = Decimal(0)
    ) -> None:
        """Keeps a run's calls here instead of in the database, for a user whose other
        calls today cost spent_before"""
        super().__init__(
            "research-agent",
            "openai",
            spend,
            async_sessionmaker(),
            UUID(USER),
            uuid7(),
        )
        self._spent_before = spent_before

    @override
    async def _save(self, usage: ModelUsage | ToolUsage) -> None:
        """Saves nothing, as the calls stay here"""

    async def run_spent(self) -> Decimal:
        """What this run's calls cost"""
        return sum((call.cost for call in self._calls), Decimal(0))

    async def spent_today(self) -> Decimal:
        """What the user's calls today cost, this run's included"""
        return self._spent_before + await self.run_spent()


class WaitingChatModel(ScriptedChatModel):
    called: threading.Event = Field(default_factory=threading.Event)
    answers: threading.Event = Field(default_factory=threading.Event)

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """Answers as ScriptedChatModel does, the first request only once answers is
        set"""
        if not self.requests:
            self.called.set()
            assert self.answers.wait(10)
        return super()._generate(messages, stop, run_manager, **kwargs)


def support_verdict(verdict: str, reason: str = "The lines say so.") -> AIMessage:
    """A support checker's reply giving verdict, as the completion gate asks for it"""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "SupportVerdict",
                "args": {"reason": reason, "verdict": verdict},
                "id": "verdict",
            }
        ],
    )


def topic_tags(topics: Sequence[str] = (), claimed: Sequence[str] = ()) -> AIMessage:
    """A labels model's reply naming topics and those the user claims"""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "TopicTags",
                "args": {"topics": list(topics), "claimed": list(claimed)},
                "id": "tags",
            }
        ],
    )


@dataclass
class RememberingStore:
    memories: dict[UUID, list[str]] = field(default_factory=dict)
    queries: list[str] = field(default_factory=list)
    retained: list[tuple[str, str]] = field(default_factory=list)

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """Every memory the user has, whatever the query, which it records"""
        self.queries.append(query)
        return list(self.memories.get(user_id, []))

    async def retain(
        self, user_id: UUID, run_id: UUID, message_id: str, text: str
    ) -> None:
        """Records the message and keeps its text as a memory"""
        self.retained.append((message_id, text))
        self.memories.setdefault(user_id, []).append(text)

    async def finish(self) -> None:
        """Has nothing going on"""


@dataclass
class Realm:
    issuer: str
    jwks_url: str
    key: rsa.RSAPrivateKey
    kid: str
    fetches: list[str] = field(default_factory=list)
    exchanged: list[str] = field(default_factory=list)
    signed_in: list[str] = field(default_factory=list)

    def token(self, **claims: object) -> str:
        """A token signed by the realm's key, for USER through zumi-channel unless
        claims say otherwise"""
        now = int(time.time())
        return jwt.encode(
            {
                "iss": self.issuer,
                "aud": ["zumi-harness"],
                "azp": "zumi-channel",
                "sub": USER,
                "typ": "Bearer",
                "iat": now,
                "exp": now + 300,
                **claims,
            },
            self.key,
            algorithm="RS256",
            headers={"kid": self.kid},
        )

    def headers(self, **claims: object) -> dict[str, str]:
        """An Authorization header carrying token(**claims)"""
        return {"Authorization": f"Bearer {self.token(**claims)}"}


class _JwksHandler(BaseHTTPRequestHandler):
    realm: Realm

    def do_GET(self) -> None:
        self.realm.fetches.append(self.path)
        key = json.loads(
            jwt.algorithms.RSAAlgorithm.to_jwk(self.realm.key.public_key())
        )
        body = json.dumps(
            {"keys": [{**key, "kid": self.realm.kid, "use": "sig", "alg": "RS256"}]}
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self) -> None:
        """Signs the harness's client in with client credentials, or exchanges a subject
        token for the audience asked for, as Keycloak's standard token exchange does for
        the harness's client"""
        form = {
            key: values[0]
            for key, values in parse_qs(
                self.rfile.read(int(self.headers["Content-Length"])).decode()
            ).items()
        }
        credentials = base64.b64encode(f"zumi-harness:{CLIENT_SECRET}".encode())
        if self.headers["Authorization"] != f"Basic {credentials.decode()}":
            self.send_response(401)
            self.end_headers()
            return
        if form["grant_type"] == "client_credentials":
            token = self.realm.token(
                aud=["zumi-api"], azp="zumi-harness", sub=HARNESS_ACCOUNT
            )
            self.realm.signed_in.append(token)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"access_token": token, "expires_in": 300}).encode()
            )
            return
        subject = jwt.decode(
            form["subject_token"],
            self.realm.key.public_key(),
            algorithms=["RS256"],
            audience="zumi-harness",
        )
        token = self.realm.token(
            aud=[form["audience"]], azp="zumi-harness", sub=subject["sub"]
        )
        self.realm.exchanged.append(token)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"access_token": token}).encode())

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def realm(monkeypatch: pytest.MonkeyPatch) -> Iterator[Realm]:
    """A stand-in for the Keycloak realm, serving its own key's JWKS, which the
    app's settings point at"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _JwksHandler)
    found = Realm(
        issuer=ISSUER,
        jwks_url=f"http://127.0.0.1:{server.server_port}/certs",
        key=rsa.generate_private_key(public_exponent=65537, key_size=2048),
        kid="test-key",
    )
    _JwksHandler.realm = found
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ZUMI_HARNESS_AUTH__ISSUER", found.issuer)
    monkeypatch.setenv("ZUMI_HARNESS_AUTH__JWKS_URL", found.jwks_url)
    monkeypatch.setenv(
        "ZUMI_HARNESS_AUTH__TOKEN_URL", f"http://127.0.0.1:{server.server_port}/token"
    )
    monkeypatch.setenv("KEYCLOAK_HARNESS_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()
    yield found
    server.shutdown()


@pytest.fixture
def database(realm: Realm, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """A schema of its own holding the harness's tables and one holding the agent
    runtime's, which the app uses; wakes are looked for only after 30 s, so a test that
    wakes a thread needs NOTIFY to work, a failed wake is tried again after 1 s and a
    dead process's runs go back to the queue after 5 s"""
    suffix = uuid4().hex[:8]
    schema = f"harness_test_{suffix}"
    runtime_schema = f"agent_runtime_test_{suffix}"
    engine = create_engine(
        DATABASE_URL, connect_args={"options": f"-c search_path={schema}"}
    )
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        Base.metadata.create_all(connection)
    monkeypatch.setenv("ZUMI_HARNESS_DATABASE__URL", DATABASE_URL)
    monkeypatch.setenv("ZUMI_HARNESS_DATABASE__SCHEMA_NAME", schema)
    monkeypatch.setenv("ZUMI_HARNESS_AGENT_RUNTIME__SCHEMA_NAME", runtime_schema)
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__POLL_S", "30")
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__CANCEL_WAIT_S", "45")
    monkeypatch.setenv("ZUMI_HARNESS_RUNS__WAKE_RETRY_S", "1")
    monkeypatch.setenv(
        "ZUMI_HARNESS_AGENT_RUNTIME__OVERRIDES",
        json.dumps(
            {
                "leases.heartbeat": "1s",
                "leases.dead_after": "5s",
                "leases.sweep_interval": "1s",
                "streams.poll_interval": "1s",
                "ended_runs.retry_after": "1s",
            }
        ),
    )
    get_settings.cache_clear()
    subprocess.run(
        ["agent-runtime", "migrate"],
        env={
            **os.environ,
            "AGENT_RUNTIME_DATABASE__URL": psycopg_url(get_settings().database),
            "AGENT_RUNTIME_DATABASE__SCHEMA_NAME": runtime_schema,
        },
        check=True,
        capture_output=True,
    )
    yield engine
    with engine.begin() as connection:
        connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        connection.execute(text(f'DROP SCHEMA "{runtime_schema}" CASCADE'))
    engine.dispose()


def crash(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the agent runtime of client's app, the newest one running, and stops the
    app, as a crash of its process does"""
    stopped: list[int] = []
    monkeypatch.setattr("src.app.app.signal.raise_signal", stopped.append)
    [core] = subprocess.run(
        ["pgrep", "-n", "-P", str(os.getpid()), "agent-runtime"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    os.kill(int(core), signal.SIGKILL)
    deadline = time.monotonic() + 10
    while not stopped and time.monotonic() < deadline:
        time.sleep(0.05)
    assert stopped == [signal.SIGTERM]
    with pytest.raises(RuntimeExited):
        client.__exit__(None, None, None)


@pytest.fixture
def run_id(database: Engine) -> UUID:
    """A run of USER's general thread, in the test's schema"""
    run = uuid7()
    with database.begin() as connection:
        thread = connection.execute(
            text(
                "INSERT INTO threads (user_id, kind) "
                "VALUES (:user, 'general') RETURNING id"
            ),
            {"user": USER},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO runs (id, thread_id, client_id) "
                "VALUES (:run, :thread, 'zumi-channel')"
            ),
            {"run": run, "thread": thread},
        )
    return run


@pytest.fixture
async def sessions(database: Engine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The app's sessions on the test's schema"""
    settings = get_settings()
    engine = create_async_engine(settings.database)
    yield async_sessionmaker(engine)
    await engine.dispose()


async def _unsent(message: OutboxMessageRead) -> bool:
    """Fails the test, which relays no message"""
    pytest.fail(f"{message.subject} was relayed")


@pytest.fixture
async def runner(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Runner]:
    """The app's runner on the test's schemas, with an agent runtime of its own that
    runs no agent"""
    settings = get_settings()
    async with AgentRuntime.start(agent_runtime_settings(settings)) as runtime:
        yield Runner(
            sessions,
            runtime,
            None,
            OutboxWorker(
                sessions,
                (),
                _unsent,
                heartbeat_s=settings.runs.heartbeat_s,
                dead_after_s=settings.runs.dead_after_s,
                look_s=settings.nats.relay_s,
                retry_s=settings.nats.relay_s,
            ),
            settings.database,
            settings.runs,
            partial(record_cited_sources, settings.source_refresh.first_check_days),
        )


@pytest.fixture
def nats_streams(monkeypatch: pytest.MonkeyPatch) -> Iterator[NatsSettings]:
    """NATS settings of the test's own, which the app's settings use: streams named for
    the test and a relay every 0.2 s; the streams are deleted at the end"""
    if not NATS_URL:
        pytest.skip("ZUMI_HARNESS_TEST_NATS_URL is not set")
    suffix = uuid4().hex[:8]
    monkeypatch.setenv("ZUMI_HARNESS_NATS__URL", NATS_URL)
    monkeypatch.setenv(
        "ZUMI_HARNESS_NATS__RUNS_STARTED_STREAM", f"runs_started_{suffix}"
    )
    monkeypatch.setenv(
        "ZUMI_HARNESS_NATS__CITATIONS_REFRESH_STREAM", f"citations_refresh_{suffix}"
    )
    monkeypatch.setenv("ZUMI_HARNESS_NATS__RELAY_S", "0.2")
    get_settings.cache_clear()
    settings = get_settings().nats
    yield settings

    async def delete_streams() -> None:
        connection = await nats.connect(NATS_URL)
        for stream in (
            settings.runs_started_stream,
            settings.citations_refresh_stream,
        ):
            with suppress(NotFoundError):
                await connection.jetstream().delete_stream(stream)
        await connection.close()

    asyncio.run(delete_streams())


@pytest.fixture
def local_e2b(monkeypatch: pytest.MonkeyPatch) -> LocalE2B:
    """An E2B stand-in whose sandboxes run their commands on this machine"""
    fake = LocalE2B()
    monkeypatch.setattr(AsyncSandbox, "create", fake.create)
    return fake
