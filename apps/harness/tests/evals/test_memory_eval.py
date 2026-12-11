from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import pytest

from evals.memory.meter import TokenMeter
from evals.memory.runner import run_scenario
from evals.memory.scenarios import load_scenarios
from evals.memory.stores import HindsightEvalStore
from src.agents.memory import retain_mission
from src.clients.hindsight import HindsightMemory
from src.core.config import MemorySettings
from tests.conftest import HINDSIGHT_URL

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
            HINDSIGHT_URL,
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
