import asyncio
from collections.abc import Sequence

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from uuid_utils.compat import uuid7

from agent_runtime import AgentRuntime, MultitaskStrategy, RunContext, RunHandler
from agent_runtime.langgraph import RuntimeCheckpointer, SteerMiddleware, run_graph


def read_messages(input: bytes) -> Sequence[AnyMessage]:
    return [HumanMessage(input.decode(), id=input.decode())]


async def test_a_run_adds_the_messages_of_the_steer_runs_queued_on_its_thread(
    runtime: AgentRuntime,
) -> None:
    steered = asyncio.Event()
    graph = create_agent(
        GenericFakeChatModel(messages=iter([AIMessage("Both noted.")])),
        middleware=[SteerMiddleware(read_messages)],
        checkpointer=RuntimeCheckpointer(runtime),
    )

    async def chat(ctx: RunContext) -> bytes | None:
        await steered.wait()
        async for _ in run_graph(ctx, graph, {"messages": read_messages(ctx.input)}):
            pass
        return None

    thread_id = uuid7()
    async with runtime.worker({"steered": RunHandler(chat)}):
        active = await runtime.runs.create(
            thread_id, "steered", run_id=uuid7(), input=b"hi"
        )
        await runtime.runs.create(
            thread_id,
            "steered",
            run_id=uuid7(),
            input=b"also",
            multitask_strategy=MultitaskStrategy.steer,
        )
        steered.set()
        await runtime.runs.join(active.run.run_id)
    state = await graph.aget_state({"configurable": {"thread_id": str(thread_id)}})

    assert [message.text for message in state.values["messages"]] == [
        "hi",
        "also",
        "Both noted.",
    ]
