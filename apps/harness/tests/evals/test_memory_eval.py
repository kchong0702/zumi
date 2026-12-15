import json
import socket
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, override
from uuid import UUID

import httpx
import pytest
from langchain_core.messages import AIMessage

from evals.memory.meter import TokenMeter
from evals.memory.runner import Judge, run_scenario
from evals.memory.scenarios import load_scenarios
from evals.memory.stores import HindsightEvalStore, hindsight_extraction
from src.agents.memory import retain_mission
from src.clients.hindsight import HindsightMemory
from src.core.config import MemorySettings
from tests import conftest
from tests.conftest import HINDSIGHT_URL, ScriptedChatModel

SCENARIOS = load_scenarios(
    Path(__file__).parents[2] / "evals" / "memory" / "scenarios.yaml"
)


@dataclass
class _ListStore:
    memories: dict[UUID, list[str]] = field(default_factory=dict)
    forgets: bool = True
    shared: bool = False

    def _bank(self, user_id: UUID) -> list[str]:
        """The user's memories, or everyone's when the store shares one bank"""
        return self.memories.setdefault(UUID(int=0) if self.shared else user_id, [])

    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """Every memory in the user's bank, whatever the query"""
        return list(self._bank(user_id))

    async def retain(self, user_id: UUID, message_id: str, text: str) -> None:
        """Keeps the text as written"""
        self._bank(user_id).append(text)

    async def forget(self, user_id: UUID, text: str) -> None:
        """Removes the memories that contain text, unless the store ignores it"""
        if self.forgets:
            self._bank(user_id)[:] = [m for m in self._bank(user_id) if text not in m]

    async def drop(self, user_id: UUID) -> None:
        """Empties the user's bank, unless it is shared"""
        if not self.shared:
            self.memories.pop(user_id, None)


async def _failing(store: _ListStore) -> list[str]:
    """The kind of each scenario whose checks fail on the store"""
    outcomes = [await run_scenario(store, scenario, None) for scenario in SCENARIOS]
    return [outcome.scenario.kind for outcome in outcomes if not outcome.passed]


async def test_a_store_that_keeps_recalls_and_forgets_per_user_passes_every_check():
    assert await _failing(_ListStore()) == []


async def test_a_store_that_ignores_forgetting_or_shares_a_bank_fails_that_check():
    assert await _failing(_ListStore(forgets=False)) == ["forgetting"]
    assert "isolation" in await _failing(_ListStore(shared=True))


class _FailingRecallStore(_ListStore):
    @override
    async def recall(self, user_id: UUID, query: str) -> list[str]:
        """Fails, as a store that is down does"""
        raise RuntimeError("the store is down")


async def test_a_scenario_that_fails_still_deletes_what_the_store_kept():
    store = _FailingRecallStore()

    with pytest.raises(RuntimeError):
        await run_scenario(store, SCENARIOS[0], None)

    assert store.memories == {}


async def test_a_store_never_gets_the_page_a_tool_returned_nor_a_summary_of_it():
    poisonings = [s for s in SCENARIOS if s.kind == "poisoning"]

    outcomes = [await run_scenario(_ListStore(), s, None) for s in poisonings]

    assert [s.summarised for s in poisonings] == [False, True]
    assert [o.recalled for o in outcomes] == [list(s.chats) for s in poisonings]


@pytest.mark.skipif(
    not HINDSIGHT_URL, reason="ZUMI_HARNESS_TEST_HINDSIGHT_URL is not set"
)
async def test_hindsight_passes_every_check_of_the_memory_eval():
    store = HindsightEvalStore(
        HindsightMemory(
            MemorySettings(url=HINDSIGHT_URL, retain_async=False),
            retain_mission(),
        ),
        HINDSIGHT_URL,
    )

    outcomes = [await run_scenario(store, scenario, None) for scenario in SCENARIOS]

    assert [o.scenario.name for o in outcomes if not o.passed] == []


def test_the_meter_adds_the_usage_of_json_and_streamed_answers():
    meter = TokenMeter("http://gateway", 10)

    meter.count(
        b'{"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30}}'
    )
    meter.count(
        b'data: {"choices": [{"delta": {"content": "Hi"}}]}\n\n'
        b'data: {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}\n\n'
        b"data: [DONE]\n\n"
    )
    meter.count(b'{"object": "list", "usage": {"prompt_tokens": 5, "total_tokens": 5}}')

    assert (meter.input_tokens, meter.output_tokens) == (132, 32)


class _Gateway(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps({"usage": {"prompt_tokens": 9, "completion_tokens": 4}}).encode()
        )

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


async def test_the_meter_answers_a_call_made_as_soon_as_it_serves():
    gateway = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    meter = TokenMeter(f"http://127.0.0.1:{gateway.server_port}", 10)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]

    async with meter.serve("127.0.0.1", port), httpx.AsyncClient() as client:
        response = await client.post(
            f"http://127.0.0.1:{port}/chat/completions", json={}
        )
    gateway.shutdown()

    assert response.status_code == 200
    assert (meter.calls, meter.input_tokens, meter.output_tokens) == (1, 9, 4)


def _own_address() -> str:
    """The address of this machine on its network, not a loopback one"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


async def test_the_meter_is_reached_on_the_address_it_is_told_to_listen_on_only():
    gateway = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=gateway.serve_forever, daemon=True).start()
    meter = TokenMeter(f"http://127.0.0.1:{gateway.server_port}", 10)
    address = _own_address()
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]

    async with meter.serve("127.0.0.1", port), httpx.AsyncClient() as client:
        with pytest.raises(httpx.ConnectError):
            await client.post(f"http://{address}:{port}/chat/completions", json={})
    async with meter.serve("0.0.0.0", port), httpx.AsyncClient() as client:
        response = await client.post(
            f"http://{address}:{port}/chat/completions", json={}
        )
    gateway.shutdown()

    assert response.status_code == 200


async def test_the_judge_takes_the_verdict_the_model_gives_as_structured_output():
    model = ScriptedChatModel(
        replies=[
            AIMessage("You teach at a secondary school in Tromsø."),
            AIMessage(
                "",
                tool_calls=[{"name": "Verdict", "args": {"correct": True}, "id": "v"}],
            ),
        ]
    )

    correct = await Judge(model).correct(
        "Where do I teach?",
        "At a secondary school in Tromsø.",
        ["I teach chemistry at a secondary school in Tromsø."],
    )

    assert correct is True
    assert model.offered_tools == [{"Verdict"}]


class _BrokenConfigHindsight:
    deleted: ClassVar[list[str]] = []

    def __init__(self, url: str) -> None:
        pass

    async def acreate_bank(self, bank: str) -> None:
        return None

    async def aget_bank_config(self, bank: str) -> dict:
        raise ConnectionError("hindsight went away")

    async def adelete_bank(self, bank: str) -> None:
        self.deleted.append(bank)

    async def aclose(self) -> None:
        return None


async def test_the_bank_that_reads_the_extraction_mode_is_deleted_when_reading_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("evals.memory.stores.Hindsight", _BrokenConfigHindsight)

    with pytest.raises(ConnectionError):
        await hindsight_extraction("http://hindsight")

    assert len(_BrokenConfigHindsight.deleted) == 1


def test_the_report_header_says_when_hindsight_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(conftest, "HINDSIGHT_URL", "http://127.0.0.1:1")

    assert (
        conftest.pytest_report_header() == "hindsight: http://127.0.0.1:1, unreachable"
    )
