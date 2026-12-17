import hashlib
from uuid import UUID

import jwt
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from src.clients.errors import UploadUnreadable
from src.clients.zumi_api import RunTokenAuth, ZumiApi, zumi_api_client
from src.core.config import get_settings
from tests.agents.zumi.test_zumi import (
    RUN_ID,
    SOMEONE_ELSE,
    ZumiApiStandIn,
    _harness,
    _serve,
    _zumi_api,
)
from tests.conftest import USER, Realm

PDF = b"%PDF-1.4 a paper"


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
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", f"{url}/api/mcp")
        monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__API_URL", url)
        get_settings.cache_clear()
        settings = get_settings()
        api = zumi_api_client(
            settings.mcp_hub, settings.zumi_api, settings.auth, settings.client_secret
        )
        assert api is not None
        sha256 = hashlib.sha256(PDF).hexdigest()

        stored = await RunTokenAuth(
            api, "run-1", UUID(USER), registered=True
        ).store_source(sha256, "application/pdf", PDF, from_user=True)
        unregistered = await RunTokenAuth(
            api, "run-2", UUID(USER), registered=False
        ).store_source(sha256, "application/pdf", PDF, from_user=True)
        refused = await RunTokenAuth(
            api, "run-1", UUID(USER), registered=True
        ).store_source("0" * 64, "application/pdf", PDF, from_user=False)

    assert stored == f"https://zumi.test/api/sources/{sha256}"
    assert unregistered is None
    assert refused is None
    assert kept == [
        {
            "run": "run-1",
            "user": USER,
            "origin": "user",
            "type": "application/pdf",
            "content": PDF,
        }
    ]


def _uploads_api(
    api: ZumiApiStandIn, uploads: dict[tuple[str, str], bytes | int]
) -> FastAPI:
    """A Zumi API that hands a run the files its user uploaded, by their SHA-256, to
    the run's token, as the contract in #101 says, answering a status kept in place
    of a file with that status"""
    app = _zumi_api(api)

    @app.get("/api/uploads/{sha256}")
    async def upload(sha256: str, request: Request) -> Response:
        try:
            claims = jwt.decode(
                request.headers.get("authorization", "").removeprefix("Bearer "),
                api.realm.key.public_key(),
                algorithms=["RS256"],
                audience="zumi-hub",
            )
        except jwt.PyJWTError:
            return Response(status_code=401)
        run = api.runs.get(request.headers.get("Run-Id", ""))
        if run is None or run[0] != claims["sub"]:
            return Response(status_code=403)
        content = uploads.get((claims["sub"], sha256), 404)
        if isinstance(content, int):
            return JSONResponse({"code": "refused", "message": "No"}, content)
        return Response(content, media_type="application/pdf")

    return app


def _client(url: str, monkeypatch: pytest.MonkeyPatch) -> ZumiApi:
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__URL", f"{url}/api/mcp")
    monkeypatch.setenv("ZUMI_HARNESS_MCP_HUB__API_URL", url)
    get_settings.cache_clear()
    settings = get_settings()
    api = zumi_api_client(
        settings.mcp_hub, settings.zumi_api, settings.auth, settings.client_secret
    )
    assert api is not None
    return api


async def test_a_run_reads_a_file_its_user_uploaded_with_the_runs_token(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    sha256 = hashlib.sha256(PDF).hexdigest()
    stand_in = ZumiApiStandIn(realm, runs={RUN_ID: (USER, "sothoth")})
    for url in _serve(_uploads_api(stand_in, {(USER, sha256): PDF}), path=""):
        auth = RunTokenAuth(_client(url, monkeypatch), RUN_ID, UUID(USER), True)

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
    stand_in = ZumiApiStandIn(realm, runs={RUN_ID: (USER, "sothoth")})
    for url in _serve(_uploads_api(stand_in, {(owner, sha256): stored}), path=""):
        auth = RunTokenAuth(
            _client(url, monkeypatch), RUN_ID, UUID(run_user), registered
        )

        with pytest.raises(UploadUnreadable, match=refusal):
            await auth.read_upload(sha256, max_bytes)


async def test_a_file_whose_bytes_do_not_match_its_hash_is_unreadable(
    realm: Realm, monkeypatch: pytest.MonkeyPatch
):
    sha256 = hashlib.sha256(b"another file").hexdigest()
    stand_in = ZumiApiStandIn(realm, runs={RUN_ID: (USER, "sothoth")})
    for url in _serve(_uploads_api(stand_in, {(USER, sha256): PDF}), path=""):
        auth = RunTokenAuth(_client(url, monkeypatch), RUN_ID, UUID(USER), True)

        with pytest.raises(UploadUnreadable, match="doesn't match"):
            await auth.read_upload(sha256, 1000)
