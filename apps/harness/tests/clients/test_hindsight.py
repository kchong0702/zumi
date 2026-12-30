import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import aclosing, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar, override
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from hindsight_client import Hindsight
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from src.agents.memory import retain_mission
from src.clients.hindsight import HindsightMemory, hindsight_memory
from src.core.config import MemorySettings, get_settings
from src.features.runs.repository import get_last_memory_call
from src.features.runs.schemas import MemoryCall
from src.features.runs.usage import save_memory
from tests.conftest import DATABASE_URL, HINDSIGHT_URL, USER

needs_hindsight = pytest.mark.skipif(
    not HINDSIGHT_URL, reason="ZUMI_HARNESS_TEST_HINDSIGHT_URL is not set"
)


def needs_postgres[Test: Callable[..., object]](test: Test) -> Test:
    """Marks a test that needs the harness's tables"""
    return pytest.mark.postgres(
        pytest.mark.skipif(
            not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
        )(test)
    )


async def _never(user_id: UUID) -> None:
    """No call was counted yet"""


async def _uncounted(user_id: UUID, calls: list[MemoryCall]) -> None:
    """Counts nothing"""


def _memory(
    url: str,
    timeout_s: float = 10,
    last_saved: Callable[[UUID], Awaitable[datetime | None]] = _never,
    save: Callable[[UUID, list[MemoryCall]], Awaitable[None]] = _uncounted,
) -> HindsightMemory:
    memory = hindsight_memory(
        MemorySettings(
            url=url, timeout_s=timeout_s, retain_timeout_s=timeout_s, count_every_s=1
        ),
        retain_mission(),
        last_saved,
        save,
    )
    assert memory is not None
    return memory


def _counted(url: str, sessions: async_sessionmaker[AsyncSession]) -> HindsightMemory:
    """Hindsight's memory at url, whose cost is saved as the app does"""
    return _memory(
        url,
        last_saved=partial(get_last_memory_call, sessions),
        save=partial(save_memory, sessions, get_settings().spend),
    )


async def _retained(
    memory: HindsightMemory, user_id: UUID, message_id: str, text: str
) -> None:
    """Retains text and waits until Hindsight kept it"""
    await memory.retain(user_id, uuid4(), message_id, text)
    await asyncio.gather(*memory._retaining)


def _call(ended_at: datetime, **told: object) -> dict[str, object]:
    """A model call as Hindsight lists it, which took a second and ended at ended_at"""
    return {
        "id": str(uuid4()),
        "bank_id": "b",
        "operation": "retain",
        "scope": "retain_extract_facts",
        "trace_id": None,
        "span_id": None,
        "parent_span_id": None,
        "provider": "openai",
        "model": "glm-5.3",
        "status": "success",
        "started_at": (ended_at - timedelta(seconds=1)).isoformat(),
        "ended_at": ended_at.isoformat(),
        "duration_ms": 1_000,
        "input_tokens": 1_000,
        "output_tokens": 100,
        "cached_tokens": 400,
        "thoughts_tokens": 50,
        "total_tokens": 1_100,
        "error": None,
        "llm_info": {},
        "metadata": {},
        **told,
    }


def _operation(status: str) -> dict[str, object]:
    """A consolidation as Hindsight lists it, at status"""
    return {
        "id": str(uuid4()),
        "task_type": "consolidation",
        "items_count": 0,
        "created_at": datetime.now(UTC).isoformat(),
        "status": status,
        "error_message": None,
    }


class _SlowHindsight(BaseHTTPRequestHandler):
    delay_s = 0.0
    calls: ClassVar[list[dict[str, object]]] = []
    working: ClassVar[list[str]] = []

    def _answer(self, status: int, body: dict, headers: dict[str, str]) -> None:
        time.sleep(self.delay_s)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path.endswith("/operations"):
            operations = [_operation(self.working.pop(0))] if self.working else []
            page = {"bank_id": "b", "total": len(operations), "limit": 1, "offset": 0}
            self._answer(200, {**page, "operations": operations}, {})
        elif url.path.endswith("/llm-requests"):
            since = query.get("start_date", [""])[0]
            offset, limit = int(query["offset"][0]), int(query["limit"][0])
            listed = [call for call in self.calls if str(call["started_at"]) >= since]
            page = {
                "bank_id": "b",
                "total": len(listed),
                "limit": limit,
                "offset": offset,
                "items": listed[offset : offset + limit],
            }
            self._answer(200, page, {})
        else:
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
            },
            {},
        )

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _slow_hindsight(delay_s: float, **answers: object) -> Iterator[str]:
    """A stand-in for Hindsight that answers each request after delay_s: no bank, a
    bank made, a message retained, a recall refused at capacity with Retry-After 30,
    the model calls it made and its consolidation at each status of working in turn"""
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
    assert (
        hindsight_memory(MemorySettings(), retain_mission(), _never, _uncounted) is None
    )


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


async def _all_counted(memory: HindsightMemory) -> None:
    """Waits until the retains and the counts they started ended"""
    await asyncio.gather(*memory._retaining)
    await asyncio.gather(*memory._counting.values())


def _saved(database: Engine) -> list[tuple[object, ...]]:
    """Each saved model call's id, agent, provider, model, tokens, cost and end, by its
    end"""
    with database.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT run_id, agent, provider, model, input_tokens, output_tokens,"
                " reasoning_tokens, cached_input_tokens, cost, created_at"
                " FROM run_model_usage ORDER BY created_at"
            )
        ).all()
    return [tuple(row) for row in rows]


@needs_postgres
async def test_a_retain_and_what_hindsight_does_later_are_each_counted_once(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    now = datetime.now(UTC)
    extraction, consolidation = _call(now), _call(now + timedelta(seconds=2))
    calls = [extraction]

    with _slow_hindsight(0.3, calls=calls, working=["pending", "processing"]) as url:
        memory = _counted(url, sessions)
        started = time.monotonic()
        await memory.retain(UUID(USER), uuid4(), "m-1", "I know Kubernetes.")
        took = time.monotonic() - started
        while not _saved(database):
            await asyncio.sleep(0.1)
        calls.insert(0, consolidation)
        await _all_counted(memory)
        counted = _saved(database)

        await _retained(memory, UUID(USER), "m-2", "I speak Norwegian.")
        await _all_counted(memory)

    assert took < 0.2
    assert counted == [
        (
            *(UUID(call["id"]), "memory", "gateway", "glm-5.3"),
            *(1_000, 150, 50, 400, Decimal("0.001604")),
            datetime.fromisoformat(str(call["ended_at"])),
        )
        for call in (extraction, consolidation)
    ]
    assert _saved(database) == counted


@needs_postgres
async def test_what_a_stopped_app_did_not_count_is_counted_at_the_next_retain(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    now = datetime.now(UTC)
    calls = [_call(now - timedelta(days=9) + timedelta(seconds=n)) for n in range(501)]
    calls.reverse()

    with _slow_hindsight(0, calls=calls) as url:
        stopped = _counted(url, sessions)
        await _retained(stopped, UUID(USER), "m-1", "I know Kubernetes.")
        counting = stopped._counting[UUID(USER)]
        await stopped.finish()
        await asyncio.wait([counting])
        left = _saved(database)

        memory = _counted(url, sessions)
        await _retained(memory, UUID(USER), "m-2", "I speak Norwegian.")
        await _all_counted(memory)

    assert left == []
    assert {row[0] for row in _saved(database)} == {UUID(call["id"]) for call in calls}


@needs_postgres
async def test_two_processes_counting_the_same_calls_save_each_once(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    calls = [MemoryCall.model_validate(_call(datetime.now(UTC)), extra="ignore")]
    save = partial(save_memory, sessions, get_settings().spend, UUID(USER), calls)

    await asyncio.gather(*(save() for _ in range(8)))

    assert len(_saved(database)) == 1


async def test_a_count_that_cannot_reach_the_database_is_logged():
    async def unreachable(user_id: UUID) -> None:
        raise OperationalError("SELECT", {}, ConnectionError())

    with (
        _slow_hindsight(0, working=["pending"]) as url,
        capture_logs() as logs,
    ):
        memory = _memory(url, last_saved=unreachable)
        await _retained(memory, uuid4(), "m-1", "I know Kubernetes.")
        await _all_counted(memory)

    assert [log["event"] for log in logs] == [
        "counting what the user's memories cost failed"
    ]


@needs_postgres
async def test_a_call_hindsight_reports_no_tokens_for_is_logged_once(
    database: Engine, sessions: async_sessionmaker[AsyncSession]
):
    call = _call(
        datetime.now(UTC), input_tokens=None, output_tokens=None, thoughts_tokens=None
    )

    with (
        _slow_hindsight(0, calls=[call], working=["pending"]) as url,
        capture_logs() as logs,
    ):
        memory = _counted(url, sessions)
        await _retained(memory, UUID(USER), "m-1", "I know Kubernetes.")
        await _all_counted(memory)

    assert [log["event"] for log in logs] == [
        "Hindsight didn't report what a call used"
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
