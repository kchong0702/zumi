from collections.abc import AsyncIterator

from langgraph.checkpoint.conformance import checkpointer_test, validate

from agent_runtime import AgentRuntime
from agent_runtime.langgraph import RuntimeCheckpointer


async def test_the_checkpointer_passes_langgraph_conformance(
    runtime: AgentRuntime,
) -> None:
    @checkpointer_test(name="RuntimeCheckpointer")
    async def checkpointer() -> AsyncIterator[RuntimeCheckpointer]:
        yield RuntimeCheckpointer(runtime)

    report = await validate(checkpointer)

    assert {
        name: result.failures
        for name, result in report.results.items()
        if result.passed is False
    } == {}
    assert {name for name, result in report.results.items() if result.passed} == {
        "put",
        "put_writes",
        "get_tuple",
        "list",
        "delete_thread",
        "delta_channel_history",
    }
