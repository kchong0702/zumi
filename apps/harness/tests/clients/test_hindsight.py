import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager
from decimal import Decimal
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar, override
from uuid import UUID, uuid4

import pytest
from hindsight_client import Hindsight
from langchain_core.messages.ai import UsageMetadata
from sqlalchemy import Engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.agents.memory import retain_mission
from src.clients.hindsight import HindsightMemory, hindsight_memory
from src.core.config import MemorySettings, get_settings
from src.features.runs.usage import save_memory
from tests.conftest import DATABASE_URL, HINDSIGHT_URL, USER

needs_hindsight = pytest.mark.skipif(
    not HINDSIGHT_URL, reason="ZUMI_HARNESS_TEST_HINDSIGHT_URL is not set"
)


async def _uncounted(user_id: UUID, run_id: str, usage: UsageMetadata) -> None:
    """Counts nothing"""


def _memory(
    url: str,
    timeout_s: float = 10,
    save: Callable[[UUID, str, UsageMetadata], Awaitable[None]] = _uncounted,
) -> HindsightMemory:
    memory = hindsight_memory(
        MemorySettings(url=url, timeout_s=timeout_s, retain_timeout_s=timeout_s),
        retain_mission(),
        save,
    )
    assert memory is not None
    return memory


async def _retained(
    memory: HindsightMemory, user_id: UUID, message_id: str, text: str
) -> None:
    """Retains text and waits until Hindsight kept it"""
    await memory.retain(user_id, "run-1", message_id, text)
    await asyncio.gather(*memory._retaining)


class _SlowHindsight(BaseHTTPRequestHandler):
    delay_s = 0.0
    usage: ClassVar[dict[str, int] | None] = {
        "input_tokens": 1_000,
        "output_tokens": 100,
        "total_tokens": 1_100,
        "cached_tokens": 400,
        "thoughts_tokens": 50,
    }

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
            {
                "success": True,
                "bank_id": "b",
                "items_count": 1,
                "async": False,
                "usage": self.usage,
            },
            {},
        )

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _slow_hindsight(delay_s: float, **answers: object) -> Iterator[str]:
    """A stand-in for Hindsight that answers each request after delay_s: no bank, a
    bank made, a message retained, and a recall refused at capacity with Retry-After
    30"""
    handler = type("Handler", (_SlowHindsight,), {"delay_s": delay_s, **answers})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


async def _valid_memories(user: UUID) -> list[str]:
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        listed = await client.alist_memories(str(user), state="valid")
    return [item.text for item in listed.items]


def test_no_memory_store_is_made_without_a_hindsight_url():
    assert hindsight_memory(MemorySettings(), retain_mission(), _uncounted) is None


async def test_an_unreachable_hindsight_recalls_nothing_and_fails_no_turn():
    memory = _memory("http://127.0.0.1:9")
    user = uuid4()

    with capture_logs() as logs:
        recalled = await memory.recall(user, "What do I know?")
        await _retained(memory, user, "m-1", "I know Kubernetes from work.")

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
        await _retained(
            _memory(url, timeout_s=1.5), uuid4(), "m-1", "I know Kubernetes."
        )
        took = time.monotonic() - started

    assert took < 1.9
    assert [log["event"] for log in logs] == ["retaining the user's message failed"]


@pytest.mark.postgres
@pytest.mark.skipif(
    not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
)
async def test_a_turn_goes_on_while_a_retain_whose_cost_its_run_gets_goes_on(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    save = partial(save_memory, sessions, get_settings().spend, "glm-5.3")

    with _slow_hindsight(0.3) as url:
        memory = _memory(url, save=save)
        started = time.monotonic()
        await memory.retain(UUID(USER), "run-1", "m-1", "I know Kubernetes.")
        took = time.monotonic() - started
        await memory.finish()

    assert took < 0.2
    with database.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT run_id, agent, provider, model, input_tokens, output_tokens,"
                " reasoning_tokens, cached_input_tokens, cost FROM run_model_usage"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (
            *("run-1", "memory", "gateway", "glm-5.3"),
            *(1_000, 150, 50, 400),
            Decimal("0.001604"),
        )
    ]


async def test_a_retain_hindsight_reports_no_usage_for_is_logged():
    with _slow_hindsight(0, usage=None) as url, capture_logs() as logs:
        await _retained(_memory(url), uuid4(), "m-1", "I know Kubernetes.")

    assert [log["event"] for log in logs] == [
        "Hindsight didn't report what a retain used"
    ]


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

    await _retained(memory, user, "m-1", "I know Kubernetes from work.")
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

    await _retained(memory, user, "m-1", "I know Kubernetes from work.")
    first = await _valid_memories(user)
    await _retained(memory, user, "m-1", "I know Kubernetes from work.")
    again = await _valid_memories(user)
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.adelete_bank(str(user))

    assert first
    assert sorted(again) == sorted(first)


@needs_hindsight
async def test_the_users_bank_is_made_once_so_a_later_edit_to_it_is_kept():
    user = uuid4()

    await _retained(_memory(HINDSIGHT_URL), user, "m-1", "I know Kubernetes from work.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.acreate_bank(str(user), retain_mission="Keep only languages.")
    memory = _memory(HINDSIGHT_URL)
    await _retained(memory, user, "m-2", "I speak Norwegian.")
    await _retained(memory, user, "m-3", "I teach chemistry.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        config = await client.aget_bank_config(str(user))
        await client.adelete_bank(str(user))

    assert config["config"]["retain_mission"] == "Keep only languages."


@needs_hindsight
async def test_a_bank_deleted_since_the_last_retain_is_made_again_with_the_mission():
    memory = _memory(HINDSIGHT_URL)
    user = uuid4()

    await _retained(memory, user, "m-1", "I know Kubernetes from work.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        await client.adelete_bank(str(user))
    await _retained(memory, user, "m-2", "I speak Norwegian.")
    async with aclosing(Hindsight(HINDSIGHT_URL)) as client:
        config = await client.aget_bank_config(str(user))
        await client.adelete_bank(str(user))

    assert config["config"]["retain_mission"] == retain_mission()
