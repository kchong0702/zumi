import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, add_notification_metadata
from langchain_core.tools import tool

from src.agents.middlewares import ForceToolCallMiddleware, ForceToolContext
from tests.agents.zumi.test_zumi import HandingOverChatModel


@tool
def ask_research_agent(task: str) -> str:
    """Hands a question to the research agent"""
    return f"Researched: {task}"


@tool
def start_async_task(description: str, subagent_type: str) -> str:
    """Starts a deep research task"""
    return "Started the task."


@pytest.mark.parametrize("forced", [None, "ask_research_agent", "start_async_task"])
async def test_only_the_model_call_answering_the_user_must_call_the_tool_the_context_names(
    forced: str | None,
):
    model = HandingOverChatModel(replies=[AIMessage("Done.")])
    agent = create_agent(
        model,
        [ask_research_agent, start_async_task],
        middleware=[ForceToolCallMiddleware()],
        context_schema=ForceToolContext,
    )

    await agent.ainvoke(
        {"messages": [HumanMessage("Compare three vector databases")]},
        context=ForceToolContext(force_tool=forced),
    )

    assert model.tool_choices == ([None] if forced is None else [forced, None])


async def test_news_added_after_the_users_message_still_forces_the_tool():
    model = HandingOverChatModel(replies=[AIMessage("Done.")])
    agent = create_agent(
        model,
        [ask_research_agent],
        middleware=[ForceToolCallMiddleware()],
        context_schema=ForceToolContext,
    )
    news = add_notification_metadata(
        HumanMessage("A background task you started has an update."),
        source="async_subagent",
    )

    await agent.ainvoke(
        {"messages": [HumanMessage("Who wrote the first program?"), news]},
        context=ForceToolContext(force_tool="ask_research_agent"),
    )

    assert model.tool_choices == ["ask_research_agent", None]


async def test_a_message_the_user_did_not_type_leaves_the_model_free():
    model = HandingOverChatModel(replies=[AIMessage("Your plan is ready.")])
    agent = create_agent(
        model,
        [ask_research_agent],
        middleware=[ForceToolCallMiddleware()],
        context_schema=ForceToolContext,
    )
    news = add_notification_metadata(
        HumanMessage("A background task you started has an update."),
        source="async_subagent",
    )

    state = await agent.ainvoke(
        {"messages": [news]}, context=ForceToolContext(force_tool="ask_research_agent")
    )

    assert model.tool_choices == [None]
    assert state["messages"][-1].text == "Your plan is ready."


async def test_the_context_ignores_the_runs_other_configurable_keys():
    assert ForceToolContext.model_validate(
        {"thread_id": "t", "force_tool": "ask_research_agent"}
    ) == ForceToolContext(force_tool="ask_research_agent")
