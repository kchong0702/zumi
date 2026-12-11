from contextlib import aclosing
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


def _memory(url: str):
    memory = hindsight_memory(
        MemorySettings(url=url, retain_async=False), retain_mission()
    )
    assert memory is not None
    return memory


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
