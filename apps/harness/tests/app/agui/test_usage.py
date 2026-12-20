import asyncio
from uuid import uuid4

from src.app.agui.usage import RunUsage
from src.core.config import SpendSettings
from src.features.runs.schemas import ModelUsage, ToolUsage


async def test_a_call_that_ends_as_the_run_is_cancelled_is_still_saved_once():
    saved: list[ModelUsage | ToolUsage] = []
    saving = asyncio.Event()

    async def save(usage: ModelUsage | ToolUsage) -> None:
        saving.set()
        await asyncio.sleep(0.05)
        saved.append(usage)

    usage = RunUsage("greeter", "openai", SpendSettings(), save)
    call = uuid4()
    await usage.on_tool_start({"name": "look_up_name"}, "", run_id=call)
    ending = asyncio.create_task(usage.on_tool_end("Ada", run_id=call))
    await saving.wait()

    ending.cancel()
    await usage.saved()

    assert [(row.agent, row.failed) for row in saved] == [("greeter", False)]
