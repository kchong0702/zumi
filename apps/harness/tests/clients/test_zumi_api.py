import hashlib
from uuid import UUID

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from src.clients.zumi_api import RunTokenAuth, zumi_api_client
from src.core.config import get_settings
from tests.agents.zumi.test_zumi import _harness, _serve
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
        api = zumi_api_client(settings.mcp_hub, settings.auth, settings.client_secret)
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
