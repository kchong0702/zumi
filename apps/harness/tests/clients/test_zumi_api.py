import hashlib
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import jwt
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp

from src.clients.errors import UploadUnreadable
from src.clients.zumi_api import RunTokenAuth, ZumiApi, zumi_api_client
from src.core.config import get_settings
from tests.conftest import HARNESS_ACCOUNT, USER, Realm

RUN_ID = "7d3c9a1e-2f4b-4c6d-8e0a-1b3c5d7e9f2a"
SOMEONE_ELSE = "0b5d7f9a-3c1e-4e2a-8b6d-4f8a2c6e0d3b"
REFUSAL_STATUSES = {
    "agent_access_ended": 403,
    "not_found": 404,
    "run_ended": 409,
    "keycloak_unavailable": 502,
}
PDF = b"%PDF-1.4 a paper"


@dataclass
class ZumiApiStandIn:
    realm: Realm
    scope: str = "openid search browse tasks"
    expires_in: int = 300
    runs: dict[str, str] = field(default_factory=dict)
    registered: list[tuple[str, str]] = field(default_factory=list)
    ended: set[str] = field(default_factory=set)
    issued: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    refusal: str | None = None
    registration_refused: bool = False
    registration_failures: int = 0
    uploads: dict[tuple[str, str], tuple[str, bytes] | int] = field(
        default_factory=dict
    )
    """The files users uploaded, by user and SHA-256, or the status answered in place
    of one"""

    traceparents: list[str] = field(default_factory=list)
    """The traceparent of each request that sent one"""


def _claims(realm: Realm, request: Request) -> dict[str, str] | None:
    """The claims of the request's bearer token when the realm issued it for the Zumi
    API"""
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    try:
        return jwt.decode(
            token, realm.key.public_key(), algorithms=["RS256"], audience="zumi-api"
        )
    except jwt.PyJWTError:
        return None


def _harness(realm: Realm, request: Request) -> bool:
    """Whether the request carries the harness's own token"""
    claims = _claims(realm, request)
    return claims is not None and claims["sub"] == HARNESS_ACCOUNT


def _zumi_api(api: ZumiApiStandIn) -> FastAPI:
    """A Zumi API that registers runs as their user, ends them and issues the harness
    the run tokens of a run of the user it names, as the contract in #84 says"""
    app = FastAPI()

    @app.middleware("http")
    async def keep_traceparent(
        request: Request, answer: RequestResponseEndpoint
    ) -> Response:
        api.traceparents += request.headers.getlist("traceparent")
        return await answer(request)

    @app.put("/api/runs/{run_id}")
    async def register(run_id: UUID, request: Request) -> Response:
        claims = _claims(api.realm, request)
        if claims is None:
            return Response(status_code=401)
        if api.registration_refused:
            return JSONResponse(
                {"code": "sign_in_needed", "message": "Sign in again"}, 409
            )
        if api.registration_failures:
            api.registration_failures -= 1
            return Response(status_code=503)
        if api.runs.get(str(run_id), claims["sub"]) != claims["sub"]:
            return JSONResponse({"code": "not_found", "message": "No run"}, 404)
        api.runs[str(run_id)] = claims["sub"]
        api.registered.append((str(run_id), claims["sub"]))
        return Response(status_code=204)

    @app.delete("/api/runs/{run_id}")
    async def end(run_id: UUID, request: Request) -> Response:
        if not _harness(api.realm, request):
            return Response(status_code=403)
        api.ended.add(str(run_id))
        return Response(status_code=204)

    @app.post("/api/run-tokens")
    async def run_token(request: Request) -> Response:
        if not _harness(api.realm, request):
            return Response(status_code=403)
        asked = await request.json()
        run_id = UUID(asked["runId"])
        api.asked.append(str(run_id))
        if api.refusal is not None:
            return JSONResponse(
                {"code": api.refusal, "message": "Refused"},
                REFUSAL_STATUSES[api.refusal],
            )
        if api.runs.get(str(run_id)) != asked["userId"]:
            return JSONResponse({"code": "not_found", "message": "No run"}, 404)
        if str(run_id) in api.ended:
            return JSONResponse({"code": "run_ended", "message": "Ended"}, 409)
        token = api.realm.token(
            aud=["zumi-mcp", "zumi-harness"],
            azp="zumi-app",
            sub=api.runs[str(run_id)],
            scope=api.scope,
            exp=int(time.time()) + api.expires_in,
            jti=str(uuid4()),
        )
        api.issued.append(token)
        return JSONResponse(
            {
                "accessToken": token,
                "expiresIn": api.expires_in,
                "scope": api.scope,
            }
        )

    @app.get("/api/uploads/{sha256}")
    async def upload(sha256: str, request: Request) -> Response:
        try:
            claims = jwt.decode(
                request.headers.get("authorization", "").removeprefix("Bearer "),
                api.realm.key.public_key(),
                algorithms=["RS256"],
                audience="zumi-mcp",
            )
        except jwt.PyJWTError:
            return Response(status_code=401)
        run = api.runs.get(request.headers.get("Run-Id", ""))
        if run is None or run != claims["sub"]:
            return Response(status_code=403)
        kept = api.uploads.get((claims["sub"], sha256), 404)
        if isinstance(kept, int):
            return JSONResponse({"code": "refused", "message": "No"}, kept)
        media_type, content = kept
        return Response(content, media_type=media_type)

    return app


def _serve(app: ASGIApp, path: str = "/mcp") -> Iterator[str]:
    """Serves app with uvicorn on a free port until the test ends, yielding the URL of
    path"""
    served = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    )
    thread = threading.Thread(target=served.run, daemon=True)
    thread.start()
    while not served.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{served.servers[0].sockets[0].getsockname()[1]}{path}"
    served.should_exit = True
    thread.join(10)


def _sources_api(realm: Realm, kept: list[dict[str, object]]) -> FastAPI:
    """A Zumi API that keeps raw source files by their SHA-256, as #60's contract
    says"""
    app = FastAPI()

    @app.put("/api/sources/{sha256}")
    async def keep(sha256: str, request: Request) -> Response:
        if not _harness(realm, request):
            return Response(status_code=403)
        content = await request.body()
        if hashlib.sha256(content).hexdigest() != sha256:
            return JSONResponse({"code": "hash_mismatch", "message": "Bad hash"}, 422)
        kept.append(
            {
                "run": request.headers["Run-Id"],
                "user": request.headers["User-Id"],
                "origin": request.headers["Source-Origin"],
                "type": request.headers["Content-Type"],
                "content": content,
            }
        )
        return JSONResponse({"url": f"https://zumi.test/api/sources/{sha256}"})

    return app


async def test_a_raw_source_is_kept_by_its_hash_through_the_zumi_api(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    kept: list[dict[str, object]] = []
    for url in _serve(_sources_api(realm, kept), path=""):
        monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", f"{url}/api/mcp")
        monkeypatch.setenv("ZUMI_HARNESS_MCP__API_URL", url)
        get_settings.cache_clear()
        settings = get_settings()
        api = zumi_api_client(
            settings.mcp, settings.zumi_api, settings.auth, settings.client_secret
        )
        assert api is not None
        sha256 = hashlib.sha256(PDF).hexdigest()

        stored = await RunTokenAuth(
            api, UUID(RUN_ID), UUID(USER), registered=True
        ).store_source(sha256, "application/pdf", PDF, from_user=True)
        unregistered = await RunTokenAuth(
            api, uuid4(), UUID(USER), registered=False
        ).store_source(sha256, "application/pdf", PDF, from_user=True)
        refused = await RunTokenAuth(
            api, UUID(RUN_ID), UUID(USER), registered=True
        ).store_source("0" * 64, "application/pdf", PDF, from_user=False)

    assert stored == f"https://zumi.test/api/sources/{sha256}"
    assert unregistered is None
    assert refused is None
    assert kept == [
        {
            "run": RUN_ID,
            "user": USER,
            "origin": "user",
            "type": "application/pdf",
            "content": PDF,
        }
    ]


def _client(url: str, monkeypatch: pytest.MonkeyPatch) -> ZumiApi:
    monkeypatch.setenv("ZUMI_HARNESS_MCP__URL", f"{url}/api/mcp")
    monkeypatch.setenv("ZUMI_HARNESS_MCP__API_URL", url)
    get_settings.cache_clear()
    settings = get_settings()
    api = zumi_api_client(
        settings.mcp, settings.zumi_api, settings.auth, settings.client_secret
    )
    assert api is not None
    return api


async def test_a_run_reads_a_file_its_user_uploaded_with_the_runs_token(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    sha256 = hashlib.sha256(PDF).hexdigest()
    stand_in = ZumiApiStandIn(
        realm,
        runs={RUN_ID: USER},
        uploads={(USER, sha256): ("application/pdf", PDF)},
    )
    for url in _serve(_zumi_api(stand_in), path=""):
        auth = RunTokenAuth(_client(url, monkeypatch), UUID(RUN_ID), UUID(USER), True)

        read = await auth.read_upload(sha256, 1000)

    assert read == ("application/pdf", PDF)
    assert stand_in.asked == [RUN_ID]


@pytest.mark.parametrize(
    ("owner", "stored", "run_user", "registered", "max_bytes", "refusal"),
    [
        (SOMEONE_ELSE, PDF, USER, True, 1000, "isn't a file this user uploaded"),
        (USER, 403, USER, True, 1000, "isn't a file this user uploaded"),
        (USER, 500, USER, True, 1000, "The Zumi API could not hand over asset:"),
        (USER, PDF, SOMEONE_ELSE, True, 1000, "could not be fetched"),
        (USER, PDF, USER, False, 1000, "could not be registered to act for the user"),
        (USER, PDF, USER, True, 10, "bigger than 10 bytes"),
    ],
)
async def test_a_file_the_zumi_api_or_the_limits_refuse_is_unreadable(
    realm: Realm,
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    stored: bytes | int,
    run_user: str,
    registered: bool,
    max_bytes: int,
    refusal: str,
):
    sha256 = hashlib.sha256(PDF).hexdigest()
    stand_in = ZumiApiStandIn(
        realm,
        runs={RUN_ID: USER},
        uploads={
            (owner, sha256): stored
            if isinstance(stored, int)
            else ("application/pdf", stored)
        },
    )
    for url in _serve(_zumi_api(stand_in), path=""):
        auth = RunTokenAuth(
            _client(url, monkeypatch), UUID(RUN_ID), UUID(run_user), registered
        )

        with pytest.raises(UploadUnreadable, match=refusal):
            await auth.read_upload(sha256, max_bytes)


async def test_a_file_whose_bytes_do_not_match_its_hash_is_unreadable(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    sha256 = hashlib.sha256(b"another file").hexdigest()
    stand_in = ZumiApiStandIn(
        realm,
        runs={RUN_ID: USER},
        uploads={(USER, sha256): ("application/pdf", PDF)},
    )
    for url in _serve(_zumi_api(stand_in), path=""):
        auth = RunTokenAuth(_client(url, monkeypatch), UUID(RUN_ID), UUID(USER), True)

        with pytest.raises(UploadUnreadable, match="doesn't match"):
            await auth.read_upload(sha256, 1000)
