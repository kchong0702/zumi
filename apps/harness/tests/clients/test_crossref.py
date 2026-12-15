import asyncio
import time
from collections.abc import AsyncIterator

import httpx
import pytest

from src.clients.crossref import crossref_client, crossref_retracted
from src.core.config import CrossrefSettings

RETRACTION_TYPES = ("retraction", "withdrawal")
TIMEOUT_S = 1


def _crossref(status: int, updates: list[str], asked: list[str]) -> httpx.AsyncClient:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.raw_path.decode())
        return httpx.Response(
            status,
            json={
                "status": "ok",
                "message": {
                    "DOI": "10.1000/x",
                    "updated-by": [
                        {"DOI": "10.1000/notice", "type": update, "source": "publisher"}
                        for update in updates
                    ],
                },
            },
        )

    return httpx.AsyncClient(
        base_url="https://api.crossref.test/", transport=httpx.MockTransport(answer)
    )


@pytest.mark.parametrize(
    ("updates", "retracted"),
    [(["correction", "retraction"], True), (["correction"], False), ([], False)],
)
async def test_a_doi_is_retracted_when_crossref_records_a_retraction_type_update(
    updates: list[str], retracted: bool
):
    asked: list[str] = []

    found = await crossref_retracted(
        _crossref(200, updates, asked),
        RETRACTION_TYPES,
        TIMEOUT_S,
        "10.1016/S0140-6736(97)11096-0",
    )

    assert found is retracted
    assert asked == ["/works/10.1016%2FS0140-6736%2897%2911096-0"]


async def test_a_doi_crossref_holds_no_record_of_has_no_answer():
    assert (
        await crossref_retracted(
            _crossref(404, [], []), RETRACTION_TYPES, TIMEOUT_S, "10.1/x"
        )
        is None
    )


async def test_a_failing_crossref_raises():
    with pytest.raises(httpx.HTTPStatusError):
        await crossref_retracted(
            _crossref(503, [], []), RETRACTION_TYPES, TIMEOUT_S, "10.1/x"
        )


async def test_a_lookup_crossref_answers_too_slowly_times_out_whole():
    async def trickle() -> AsyncIterator[bytes]:
        for byte in b'{"message": {}}':
            await asyncio.sleep(0.05)
            yield bytes([byte])

    client = httpx.AsyncClient(
        base_url="https://api.crossref.test/",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=trickle())
        ),
    )
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        await crossref_retracted(client, RETRACTION_TYPES, 0.2, "10.1/x")

    assert time.monotonic() - started < 0.5


async def test_crossref_is_asked_directly_whatever_proxy_the_environment_names(
    monkeypatch: pytest.MonkeyPatch,
):
    proxied: list[bytes] = []

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        proxied.append(await reader.readline())
        writer.close()

    server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
    monkeypatch.delenv("NO_PROXY", raising=False)

    async with (
        server,
        crossref_client(
            CrossrefSettings(url="https://crossref.invalid/"), "zumi-test"
        ) as client,
    ):
        with pytest.raises(httpx.HTTPError):
            await crossref_retracted(client, RETRACTION_TYPES, TIMEOUT_S, "10.1/x")

    assert proxied == []
