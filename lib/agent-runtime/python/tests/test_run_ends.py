import asyncio

from uuid_utils.compat import uuid7

from agent_runtime import AgentRuntime, GraphHandler, RunContext, RunRead, RunStatus


async def finish(ctx: RunContext) -> bytes:
    return b"done"


async def test_an_end_hook_runs_until_it_succeeds(runtime: AgentRuntime) -> None:
    ends: list[RunRead] = []
    acknowledged = asyncio.Event()

    async def on_end(run: RunRead) -> None:
        ends.append(run)
        if len(ends) == 1:
            raise RuntimeError("not yet")
        acknowledged.set()

    async with runtime.worker({"hooked": GraphHandler(finish)}, on_end=on_end):
        created = await runtime.runs.create(
            uuid7(), "hooked", run_id=uuid7(), input=b""
        )
        await asyncio.wait_for(acknowledged.wait(), timeout=10)
        await asyncio.sleep(1.5)

    assert [(run.run_id, run.status) for run in ends] == [
        (created.run.run_id, RunStatus.success),
        (created.run.run_id, RunStatus.success),
    ]
