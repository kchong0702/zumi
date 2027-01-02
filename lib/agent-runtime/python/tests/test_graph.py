import asyncio
import json
import operator
from collections.abc import Sequence
from contextlib import aclosing
from typing import Annotated, Any, TypedDict

from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from uuid_utils.compat import uuid7

from agent_runtime import (
    AgentRuntime,
    RunContext,
    RunHandler,
    RunLost,
    RunStatus,
    ThreadStatus,
    current_run,
)
from agent_runtime.langgraph import GrpcCheckpointer, graph_config, run_graph


class Steps(TypedDict):
    steps: Annotated[list[str], operator.add]


def run_input(ctx: RunContext) -> Any:
    payload = json.loads(ctx.input)
    return Command(resume=payload["resume"]) if "resume" in payload else payload


async def test_run_graph_runs_a_graph_on_the_runs_thread(runtime: AgentRuntime) -> None:
    builder = StateGraph(Steps)
    builder.add_node("greet", lambda state: {"steps": ["greet"]})
    builder.add_edge(START, "greet")
    builder.add_edge("greet", END)
    graph = builder.compile(checkpointer=GrpcCheckpointer(runtime))

    async def chat(ctx: RunContext) -> bytes | None:
        async with aclosing(
            run_graph(ctx, graph, run_input(ctx), stream_mode=("updates",))
        ) as parts:
            async for _, mode, chunk in parts:
                await ctx.emit(mode, json.dumps(chunk).encode())
        return None

    thread_id, run_id = uuid7(), uuid7()
    async with runtime.worker({"greeter": RunHandler(chat)}):
        await runtime.runs.create(
            thread_id, "greeter", run_id=run_id, input=b'{"steps": ["start"]}'
        )
        ended = await runtime.runs.join(run_id)
    frames = [frame async for frame in runtime.runs.join_stream(run_id)]
    state = await graph.aget_state({"configurable": {"thread_id": str(thread_id)}})

    assert ended.status == RunStatus.success
    assert [getattr(frame, "payload", None) for frame in frames[1:-1]] == [
        b'{"greet": {"steps": ["greet"]}}'
    ]
    assert state.values == {"steps": ["start", "greet"]}
    assert state.metadata is not None
    assert state.metadata.get("run_id") == str(run_id)


async def test_an_interrupted_graph_resumes_with_the_answer(
    runtime: AgentRuntime,
) -> None:
    def ask(state: Steps) -> Steps:
        return {"steps": [interrupt("name?")]}

    builder = StateGraph(Steps)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    graph = builder.compile(checkpointer=GrpcCheckpointer(runtime))

    async def chat(ctx: RunContext) -> bytes | None:
        async for _ in run_graph(ctx, graph, run_input(ctx)):
            pass
        return None

    thread_id, asking, answering = uuid7(), uuid7(), uuid7()
    async with runtime.worker({"asker": RunHandler(chat)}):
        await runtime.runs.create(
            thread_id, "asker", run_id=asking, input=b'{"steps": []}'
        )
        asked = await runtime.runs.join(asking)
        paused = await runtime.threads.get(thread_id)
        await runtime.runs.create(
            thread_id,
            "asker",
            run_id=answering,
            input=b'{"resume": "Ada"}',
            interrupted_by=asking,
        )
        answered = await runtime.runs.join(answering)
    state = await graph.aget_state({"configurable": {"thread_id": str(thread_id)}})

    assert asked.status == RunStatus.interrupted
    assert (paused.status, paused.interrupted_by) == (ThreadStatus.interrupted, asking)
    assert answered.status == RunStatus.success
    assert state.values == {"steps": ["Ada"]}


async def test_a_drained_graph_resumes_from_its_checkpoint(
    runtime: AgentRuntime,
) -> None:
    calls: list[str] = []
    waiting = asyncio.Event()

    async def first(state: Steps) -> Steps:
        calls.append("first")
        ctx = current_run()
        assert ctx is not None
        waiting.set()
        await ctx.draining.wait()
        return {"steps": ["first"]}

    async def second(state: Steps) -> Steps:
        calls.append("second")
        return {"steps": ["second"]}

    builder = StateGraph(Steps)
    builder.add_node("first", first)
    builder.add_node("second", second)
    builder.add_edge(START, "first")
    builder.add_edge("first", "second")
    builder.add_edge("second", END)
    graph = builder.compile(checkpointer=GrpcCheckpointer(runtime))

    async def chat(ctx: RunContext) -> bytes | None:
        async for _ in run_graph(ctx, graph, run_input(ctx)):
            pass
        return None

    handlers = {"drained": RunHandler(chat)}
    thread_id, run_id = uuid7(), uuid7()
    async with runtime.worker(handlers):
        await runtime.runs.create(
            thread_id, "drained", run_id=run_id, input=b'{"steps": []}'
        )
        await waiting.wait()
    drained = await runtime.runs.get(run_id)
    async with runtime.worker(handlers):
        ended = await runtime.runs.join(run_id)
    state = await graph.aget_state({"configurable": {"thread_id": str(thread_id)}})

    assert drained.drains == 1
    assert ended.status == RunStatus.success
    assert calls == ["first", "second"]
    assert state.values == {"steps": ["first", "second"]}


async def test_a_lost_attempt_cannot_save_through_the_next_attempt(
    runtime: AgentRuntime,
) -> None:
    checkpointer = GrpcCheckpointer(runtime)
    retaken, tried = asyncio.Event(), asyncio.Event()
    refused: list[int] = []

    async def chat(ctx: RunContext) -> bytes | None:
        if ctx.run.attempt == 2:
            retaken.set()
            await tried.wait()
            return None
        ctx._dispatch.close()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await retaken.wait()
            try:
                await checkpointer.aput(graph_config(ctx), empty_checkpoint(), {}, {})
            except RunLost:
                refused.append(ctx.run.attempt)
            finally:
                tried.set()
        return None

    thread_id, run_id = uuid7(), uuid7()
    async with runtime.worker({"lost": RunHandler(chat)}):
        await runtime.runs.create(thread_id, "lost", run_id=run_id, input=b"")
        ended = await runtime.runs.join(run_id)
    saved = await checkpointer.aget_tuple(
        {"configurable": {"thread_id": str(thread_id)}}
    )

    assert refused == [1]
    assert (ended.status, ended.attempt) == (RunStatus.success, 2)
    assert saved is None


def merge(state: list[str] | None, writes: Sequence[list[str]]) -> list[str]:
    return [*(state or []), *(item for write in writes for item in write)]


class Items(TypedDict):
    items: Annotated[list[str], DeltaChannel(merge)]


def join(state: Items) -> Items:
    return {"items": [f"join {len(state['items'])}"]}


async def test_delta_channels_rebuild_from_parallel_writes(
    runtime: AgentRuntime,
) -> None:
    builder = StateGraph(Items)
    builder.add_node("left", lambda state: {"items": ["left"]})
    builder.add_node("right", lambda state: {"items": ["right"]})
    builder.add_node("join", join)
    builder.add_edge(START, "left")
    builder.add_edge(START, "right")
    builder.add_edge(["left", "right"], "join")
    builder.add_edge("join", END)
    graph = builder.compile(checkpointer=GrpcCheckpointer(runtime))

    async def chat(ctx: RunContext) -> bytes | None:
        async for _ in run_graph(ctx, graph, run_input(ctx)):
            pass
        return None

    thread_id = uuid7()
    async with runtime.worker({"delta": RunHandler(chat)}):
        for word in ("one", "two"):
            run_id = uuid7()
            await runtime.runs.create(
                thread_id,
                "delta",
                run_id=run_id,
                input=json.dumps({"items": [word]}).encode(),
            )
            assert (await runtime.runs.join(run_id)).status == RunStatus.success
    state = await graph.aget_state({"configurable": {"thread_id": str(thread_id)}})

    assert state.values == {
        "items": ["one", "left", "right", "join 3", "two", "left", "right", "join 7"]
    }
