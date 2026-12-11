import json
import threading
import time
from collections.abc import Iterator
from contextlib import aclosing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override
from uuid import UUID, uuid4

import pytest
from hindsight_client import Hindsight
from structlog.testing import capture_logs

from src.agents.memory import retain_mission
from src.clients.hindsight import hindsight_memory
from src.core.config import MemorySettings
from tests.conftest import HINDSIGHT_URL

needs_hindsight = pytest.mark.skipif(
    not HINDSIGHT_URL, reason="ZUMI_HARNESS_TEST_HINDSIGHT_URL is not set"
)


def _memory(url: str, timeout_s: float = 10):
    memory = hindsight_memory(
        MemorySettings(url=url, timeout_s=timeout_s, retain_async=False),
        retain_mission(),
    )
    assert memory is not None
    return memory


class _SlowHindsight(BaseHTTPRequestHandler):
    delay_s = 0.0

    def _answer(self, status: int, body: dict, headers: dict[str, str]) -> None:
        time.sleep(self.delay_s)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self) -> None:
        self._answer(404, {"detail": "Bank not found"}, {})

    def do_PUT(self) -> None:
        bank = self.path.rsplit("/", 1)[-1]
        self._answer(
            200,
            {
                "bank_id": bank,
                "name": bank,
                "disposition": {"skepticism": 3, "literalism": 3, "empathy": 3},
                "mission": "",
                "background": "",
            },
            {},
        )

    def do_POST(self) -> None:
        if self.path.endswith("/recall"):
            self._answer(503, {"detail": "At capacity"}, {"Retry-After": "30"})
            return
        self._answer(
            200,
            {"success": True, "bank_id": "b", "items_count": 1, "async": False},
            {},
        )

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _slow_hindsight(delay_s: float) -> Iterator[str]:
    """A stand-in for Hindsight that answers each request after delay_s: no bank, a
    bank made, a message retained, and a recall refused at capacity with Retry-After
    30"""
    handler = type("Handler", (_SlowHindsight,), {"delay_s": delay_s})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


async def _valid_memories(user: UUID) -> list[str]:
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        listed = await client.alist_memories(str(user), state="valid")
    return [item.text for item in listed.items]


def test_no_memory_store_is_made_without_a_hindsight_url():
    assert hindsight_memory(MemorySettings(), retain_mission()) is None


async def test_an_unreachable_hindsight_recalls_nothing_and_fails_no_turn():
    memory = _memory("http://127.0.0.1:9")
    user = uuid4()

    with capture_logs() as logs:
        recalled = await memory.recall(user, "What do I know?")
        await memory.retain(user, "m-1", "I know Kubernetes from work.")

    assert recalled == []
    assert [log["event"] for log in logs] == [
        "recalling the user's memories failed",
        "retaining the user's message failed",
    ]


async def test_a_recall_hindsight_asks_to_retry_later_gives_up_within_the_timeout():
    with _slow_hindsight(0) as url, capture_logs() as logs:
        started = time.monotonic()
        recalled = await _memory(url, timeout_s=0.5).recall(uuid4(), "What do I know?")
        took = time.monotonic() - started

    assert recalled == []
    assert took < 2
    assert [log["event"] for log in logs] == ["recalling the user's memories failed"]


async def test_a_retain_whose_calls_together_outlast_the_timeout_gives_up_at_it():
    with _slow_hindsight(1) as url, capture_logs() as logs:
        started = time.monotonic()
        await _memory(url, timeout_s=1.5).retain(uuid4(), "m-1", "I know Kubernetes.")
        took = time.monotonic() - started

    assert took < 1.9
    assert [log["event"] for log in logs] == ["retaining the user's message failed"]


@needs_hindsight
async def test_a_user_hindsight_has_no_bank_for_recalls_nothing_without_a_failure():
    with capture_logs() as logs:
        recalled = await _memory(HINDSIGHT_URL).recall(uuid4(), "What do I know?")

    assert recalled == []
    assert logs == []


@needs_hindsight
async def test_a_retained_message_is_recalled_from_the_users_own_bank_with_the_mission():
    memory = _memory(HINDSIGHT_URL)
    user, someone_else = uuid4(), uuid4()

    await memory.retain(user, "m-1", "I know Kubernetes from work.")
    recalled = await memory.recall(user, "What do I know from work?")
    others = await memory.recall(someone_else, "What do I know from work?")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        config = await client.aget_bank_config(str(user))
        await client.adelete_bank(str(user))

    assert any("Kubernetes" in text for text in recalled)
    assert others == []
    assert config["config"]["retain_mission"] == retain_mission()


@needs_hindsight
async def test_retaining_a_message_again_replaces_what_it_kept():
    memory = _memory(HINDSIGHT_URL)
    user = uuid4()

    await memory.retain(user, "m-1", "I know Kubernetes from work.")
    first = await _valid_memories(user)
    await memory.retain(user, "m-1", "I know Kubernetes from work.")
    again = await _valid_memories(user)
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.adelete_bank(str(user))

    assert first
    assert sorted(again) == sorted(first)


@needs_hindsight
async def test_the_users_bank_is_made_once_so_a_later_edit_to_it_is_kept():
    user = uuid4()

    await _memory(HINDSIGHT_URL).retain(user, "m-1", "I know Kubernetes from work.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.acreate_bank(str(user), retain_mission="Keep only languages.")
    memory = _memory(HINDSIGHT_URL)
    await memory.retain(user, "m-2", "I speak Norwegian.")
    await memory.retain(user, "m-3", "I teach chemistry.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        config = await client.aget_bank_config(str(user))
        await client.adelete_bank(str(user))

    assert config["config"]["retain_mission"] == "Keep only languages."


@needs_hindsight
async def test_a_bank_deleted_since_the_last_retain_is_made_again_with_the_mission():
    memory = _memory(HINDSIGHT_URL)
    user = uuid4()

    await memory.retain(user, "m-1", "I know Kubernetes from work.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.adelete_bank(str(user))
    await memory.retain(user, "m-2", "I speak Norwegian.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        config = await client.aget_bank_config(str(user))
        await client.adelete_bank(str(user))

    assert config["config"]["retain_mission"] == retain_mission()
