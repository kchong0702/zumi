import pytest
from uuid_utils.compat import uuid7

from agent_runtime import (
    AgentRuntime,
    MultitaskStrategy,
    RunNotFound,
    RunNotQueued,
    RunOnOtherThread,
    RunStatus,
    ThreadChanged,
    ThreadNotFound,
    ThreadNotIdle,
    ThreadStatus,
)


async def test_create_is_idempotent_by_run_id(runtime: AgentRuntime) -> None:
    thread_id, run_id = uuid7(), uuid7()

    created = await runtime.runs.create(
        thread_id, "unserved", run_id=run_id, input=b"hi"
    )
    again = await runtime.runs.create(
        thread_id, "unserved", run_id=run_id, input=b"bye"
    )

    assert created.created
    assert not again.created
    assert again.run.status == RunStatus.pending
    assert await runtime.runs.get_input(run_id) == b"hi"
    with pytest.raises(RunOnOtherThread):
        await runtime.runs.create(uuid7(), "unserved", run_id=run_id, input=b"hi")


async def test_runs_queue_behind_the_active_run(runtime: AgentRuntime) -> None:
    thread_id = uuid7()
    active = await runtime.runs.create(
        thread_id, "unserved", run_id=uuid7(), input=b"1"
    )
    queued = await runtime.runs.create(
        thread_id, "unserved", run_id=uuid7(), input=b"2"
    )

    await runtime.runs.update(queued.run.run_id, input=b"3")

    assert queued.run.status == RunStatus.queued
    assert await runtime.runs.get_input(queued.run.run_id) == b"3"
    with pytest.raises(RunNotQueued):
        await runtime.runs.update(active.run.run_id, input=b"4")
    with pytest.raises(ThreadNotIdle) as refused:
        await runtime.runs.create(
            thread_id,
            "unserved",
            run_id=uuid7(),
            input=b"5",
            multitask_strategy=MultitaskStrategy.reject,
        )
    assert refused.value.status == ThreadStatus.busy
    assert refused.value.active_run_id == active.run.run_id

    thread = await runtime.threads.cancel(thread_id)

    assert thread.status == ThreadStatus.idle
    page = await runtime.runs.list(thread_ids=[thread_id])
    assert [run.status for run in page.runs] == [
        RunStatus.cancelled,
        RunStatus.cancelled,
    ]


async def test_list_pages_newest_first(runtime: AgentRuntime) -> None:
    thread_id = uuid7()
    run_ids = [uuid7() for _ in range(3)]
    for run_id in run_ids:
        await runtime.runs.create(thread_id, "unserved", run_id=run_id, input=b"")

    first = await runtime.runs.list(thread_ids=[thread_id], page_size=2)
    second = await runtime.runs.list(
        thread_ids=[thread_id], page_size=2, page_token=first.next_page_token
    )
    picked = await runtime.runs.list(run_ids=[run_ids[1]])

    assert [run.run_id for run in first.runs + second.runs] == run_ids[::-1]
    assert second.next_page_token is None
    assert [run.run_id for run in picked.runs] == [run_ids[1]]
    await runtime.threads.delete(thread_id)


async def test_refusals_raise_their_own_errors(runtime: AgentRuntime) -> None:
    thread_id = uuid7()
    await runtime.runs.create(thread_id, "unserved", run_id=uuid7(), input=b"")
    await runtime.threads.cancel(thread_id)

    with pytest.raises(RunNotFound):
        await runtime.runs.get(uuid7())
    with pytest.raises(ThreadNotFound):
        await runtime.threads.get(uuid7())
    with pytest.raises(ThreadChanged) as changed:
        await runtime.threads.release(thread_id, interrupted_by=uuid7())
    assert changed.value.status == ThreadStatus.idle
    assert changed.value.interrupted_by is None
