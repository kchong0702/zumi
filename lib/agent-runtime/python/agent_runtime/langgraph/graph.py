from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any, cast
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config
from langgraph.pregel import Pregel
from langgraph.types import StreamMode

from agent_runtime.errors import RunDrained, RunInterrupted
from agent_runtime.worker import RunContext, find_lease


def graph_config(ctx: RunContext) -> RunnableConfig:
    """The config that runs a graph on the leased run's thread"""
    return {
        "configurable": {
            "thread_id": str(ctx.run.thread_id),
            "run_id": str(ctx.run.run_id),
        }
    }


def current_run() -> RunContext | None:
    """The leased run whose graph is running, read from LangGraph's current config"""
    try:
        run_id = get_config().get("configurable", {}).get("run_id")
    except RuntimeError:
        return None
    return find_lease(UUID(str(run_id))) if run_id else None


async def run_graph(
    ctx: RunContext,
    graph: Pregel[Any, Any, Any, Any],
    input: Any,
    *,
    context: Any = None,
    stream_mode: Sequence[StreamMode] = ("updates", "messages", "custom"),
    subgraphs: bool = True,
) -> AsyncIterator[tuple[tuple[str, ...], StreamMode, Any]]:
    """Stream the graph on the run's thread, ending the run as interrupted or drained"""
    config = graph_config(ctx)
    if ctx.resuming:
        state = await graph.aget_state(config)
        if not state.next and not state.interrupts:
            yield (), "values", state.values
            return
    stream = graph.astream(
        None if ctx.resuming else input,
        config,
        context=context,
        stream_mode=[*stream_mode, "checkpoints"],
        subgraphs=True,
    )
    async with aclosing(
        cast(AsyncGenerator[tuple[tuple[str, ...], StreamMode, Any]], stream)
    ) as parts:
        async for namespace, mode, chunk in parts:
            if mode == "checkpoints" and not namespace and ctx.draining.is_set():
                raise RunDrained
            if mode in stream_mode and (subgraphs or not namespace):
                yield namespace, mode, chunk
    state = await graph.aget_state(config)
    if state.interrupts:
        raise RunInterrupted(interrupts=state.interrupts)
