import asyncio
from datetime import timedelta

import pytest
from uuid_utils.compat import uuid7

from agent_runtime import (
    AgentRuntime,
    CancelReason,
    GraphHandler,
    MultitaskStrategy,
    RunContext,
    RunDrained,
    RunEndRead,
    RunEventRead,
    RunFailed,
    RunInterrupted,
    RunStatus,
    RunStatusRead,
    TakenRunRead,
    ThreadStatus,
)


async def echo(ctx: RunContext) -> bytes:
    for word in ctx.input.split():
        await ctx.emit("word", word)
    return ctx.input.upper()


async def interrupt(ctx: RunContext) -> bytes:
    raise RunInterrupted(result=b"asked")


async def fail(ctx: RunContext) -> bytes:
    raise RunFailed("bad_input", "the input is bad")


async def crash(ctx: RunContext) -> bytes:
    raise KeyError("a secret")


async def sleep(ctx: RunContext) -> bytes:
    await asyncio.sleep(60)
    return b""


async def chatter(ctx: RunContext) -> bytes:
    while True:
        await ctx.emit("tick", b"")


async def test_a_run_streams_its_events_then_its_end(runtime: AgentRuntime) -> None:
    async with runtime.worker({"echo": GraphHandler(echo)}):
        created = await runtime.runs.create(
            uuid7(), "echo", run_id=uuid7(), input=b"a b"
        )
        frames = [frame async for frame in runtime.runs.join_stream(created.run.run_id)]

    status, *events, end = frames
    assert isinstance(status, RunStatusRead)
    assert [
        (event.type, event.payload)
        for event in events
        if isinstance(event, RunEventRead)
    ] == [
        ("word", b"a"),
        ("word", b"b"),
    ]
    assert isinstance(end, RunEndRead)
    assert end.run.status == RunStatus.success
    assert end.run.result == b"A B"


@pytest.mark.parametrize(
    ("handler", "status", "error_code", "error", "result"),
    [
        (GraphHandler(interrupt), RunStatus.interrupted, None, None, b"asked"),
        (GraphHandler(fail), RunStatus.error, "bad_input", "the input is bad", None),
        (GraphHandler(crash), RunStatus.error, "unhandled", None, None),
        (
            GraphHandler(crash, retry_on=(ConnectionError,)),
            RunStatus.error,
            "unhandled",
            None,
            None,
        ),
        (
            GraphHandler(sleep, timeout=timedelta(milliseconds=100)),
            RunStatus.error,
            "timeout",
            None,
            None,
        ),
        (
            GraphHandler(
                sleep, timeout=timedelta(milliseconds=100), retry_on=(TimeoutError,)
            ),
            RunStatus.error,
            "timeout",
            None,
            None,
        ),
        (
            GraphHandler(chatter, timeout=timedelta(milliseconds=100)),
            RunStatus.error,
            "timeout",
            None,
            None,
        ),
    ],
)
async def test_how_a_handler_ends_decides_how_its_run_ends(
    runtime: AgentRuntime,
    handler: GraphHandler,
    status: RunStatus,
    error_code: str | None,
    error: str | None,
    result: bytes | None,
) -> None:
    graph_id = f"ending-{uuid7()}"

    async with runtime.worker({graph_id: handler}):
        created = await runtime.runs.create(
            uuid7(), graph_id, run_id=uuid7(), input=b""
        )
        ended = await runtime.runs.join(created.run.run_id)

    assert (
        ended.status,
        ended.error_code,
        ended.error,
        ended.result,
        ended.attempt,
    ) == (status, error_code, error, result, 1)


def test_run_failed_refuses_the_reserved_codes() -> None:
    with pytest.raises(ValueError, match="reserves"):
        RunFailed("timeout")


@pytest.mark.parametrize(
    ("handlers", "concurrency", "end_concurrency"),
    [
        ({}, 1, 1),
        ({"echo": GraphHandler(echo)}, 0, 1),
        ({"echo": GraphHandler(echo)}, 1, 0),
    ],
)
async def test_a_worker_refuses_what_it_cannot_run(
    runtime: AgentRuntime,
    handlers: dict[str, GraphHandler],
    concurrency: int,
    end_concurrency: int,
) -> None:
    with pytest.raises(ValueError, match="a worker needs"):
        async with runtime.worker(
            handlers, concurrency=concurrency, end_concurrency=end_concurrency
        ):
            pass


async def test_a_cancelled_run_may_emit_before_it_ends(runtime: AgentRuntime) -> None:
    started = asyncio.Event()

    async def wait(ctx: RunContext) -> bytes:
        started.set()
        try:
            while True:
                await ctx.emit("tick", b"")
        except asyncio.CancelledError:
            await ctx.emit("stopped", b"")
            raise

    async with runtime.worker({"wait": GraphHandler(wait)}):
        created = await runtime.runs.create(uuid7(), "wait", run_id=uuid7(), input=b"")
        await started.wait()
        await runtime.runs.cancel(created.run.run_id)
        frames = [frame async for frame in runtime.runs.join_stream(created.run.run_id)]

    end = frames[-1]
    assert isinstance(end, RunEndRead)
    assert end.run.status == RunStatus.cancelled
    assert end.run.cancel_reason == CancelReason.requested
    assert [frame.type for frame in frames if isinstance(frame, RunEventRead)][
        -1
    ] == "stopped"


async def test_a_run_takes_the_steer_runs_queued_on_its_thread(
    runtime: AgentRuntime,
) -> None:
    steered = asyncio.Event()
    taken: list[TakenRunRead] = []

    async def chat(ctx: RunContext) -> bytes:
        await steered.wait()
        taken.extend(await ctx.take_steers())
        return b""

    async with runtime.worker({"chat": GraphHandler(chat)}):
        thread_id = uuid7()
        active = await runtime.runs.create(
            thread_id, "chat", run_id=uuid7(), input=b"hi"
        )
        steer = await runtime.runs.create(
            thread_id,
            "chat",
            run_id=uuid7(),
            input=b"also",
            multitask_strategy=MultitaskStrategy.steer,
        )
        steered.set()
        await runtime.runs.join(active.run.run_id)
        taken_run = await runtime.runs.get(steer.run.run_id)

    assert [run.input for run in taken] == [b"also"]
    assert taken_run.status == RunStatus.cancelled
    assert taken_run.cancel_reason == CancelReason.taken
    assert taken_run.taken_by == active.run.run_id
    assert (await runtime.threads.get(thread_id)).status == ThreadStatus.idle


async def test_a_task_cancelled_while_it_takes_steers_keeps_the_lease(
    runtime: AgentRuntime,
) -> None:
    async def chat(ctx: RunContext) -> bytes:
        taking = asyncio.create_task(ctx.take_steers())
        await asyncio.sleep(0)
        taking.cancel()
        await asyncio.wait([taking])
        await ctx.take_steers()
        return b"kept"

    async with runtime.worker({"kept": GraphHandler(chat)}):
        created = await runtime.runs.create(uuid7(), "kept", run_id=uuid7(), input=b"")
        ended = await runtime.runs.join(created.run.run_id)

    assert (ended.status, ended.result, ended.attempt) == (
        RunStatus.success,
        b"kept",
        1,
    )


async def test_a_drained_run_goes_back_to_the_queue(runtime: AgentRuntime) -> None:
    leased = asyncio.Event()
    attempts: list[int] = []

    async def patient(ctx: RunContext) -> bytes:
        attempts.append(ctx.run.attempt)
        leased.set()
        if len(attempts) == 1:
            await ctx.draining.wait()
            raise RunDrained
        return b"resumed"

    handlers = {"patient": GraphHandler(patient)}
    async with runtime.worker(handlers):
        created = await runtime.runs.create(
            uuid7(), "patient", run_id=uuid7(), input=b""
        )
        await leased.wait()
    drained = await runtime.runs.get(created.run.run_id)
    async with runtime.worker(handlers):
        ended = await runtime.runs.join(created.run.run_id)

    assert (drained.status, drained.drains) == (RunStatus.pending, 1)
    assert ended.result == b"resumed"
    assert attempts == [1, 2]


async def test_an_error_the_handler_retries_on_runs_the_run_again(
    runtime: AgentRuntime,
) -> None:
    attempts: list[int] = []

    async def flaky(ctx: RunContext) -> bytes:
        attempts.append(ctx.run.attempt)
        if len(attempts) == 1:
            raise ConnectionError("the database went away")
        return b"retried"

    async with runtime.worker(
        {"flaky": GraphHandler(flaky, retry_on=(ConnectionError,))}
    ):
        created = await runtime.runs.create(uuid7(), "flaky", run_id=uuid7(), input=b"")
        ended = await runtime.runs.join(created.run.run_id)

    assert (ended.status, ended.result, ended.attempt, ended.drains) == (
        RunStatus.success,
        b"retried",
        2,
        0,
    )
    assert attempts == [1, 2]


async def test_a_run_that_keeps_failing_with_a_retried_error_ends_after_its_attempts(
    runtime: AgentRuntime,
) -> None:
    async def down(ctx: RunContext) -> bytes:
        raise ConnectionError("the database is down")

    async with runtime.worker(
        {"down": GraphHandler(down, retry_on=(ConnectionError,))}
    ):
        created = await runtime.runs.create(uuid7(), "down", run_id=uuid7(), input=b"")
        ended = await runtime.runs.join(created.run.run_id)

    assert (ended.status, ended.error_code, ended.error, ended.attempt) == (
        RunStatus.error,
        "attempts_exhausted",
        "the run failed 3 times",
        3,
    )


async def test_a_handler_that_never_ends_is_cancelled_after_the_grace(
    runtime: AgentRuntime,
) -> None:
    leased = asyncio.Event()

    async def stubborn(ctx: RunContext) -> bytes:
        leased.set()
        await asyncio.sleep(60)
        return b""

    async with runtime.worker(
        {"stubborn": GraphHandler(stubborn)}, shutdown_grace=timedelta(milliseconds=100)
    ):
        created = await runtime.runs.create(
            uuid7(), "stubborn", run_id=uuid7(), input=b""
        )
        await leased.wait()
    await runtime.runs.cancel(created.run.run_id)

    assert (await runtime.runs.join(created.run.run_id)).status == RunStatus.cancelled
