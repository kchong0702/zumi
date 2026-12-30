import time
from decimal import Decimal
from itertools import count
from typing import Any, override

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import InMemorySaver

from src.agents.sothoth.deep_research import DeepResearchMiddleware
from src.agents.sothoth.research_limits_middleware import (
    QuickSearchLimitMiddleware,
    ResearchLimitsMiddleware,
)
from src.core.config import (
    DeepResearchSettings,
    ModelPrice,
    QuickResearchSettings,
    SpendSettings,
)
from tests.conftest import KeptUsage, ScriptedChatModel

_IDS = count()
"""Numbers each tool call apart"""

ANSWER = AIMessage("Pods run containers. I couldn't cover who wrote the first one.")

SPEND = SpendSettings(
    run_limit=10.0,
    daily_limit=1.0,
    prices={
        "gpt-6-luna": ModelPrice(
            input_per_mtok=1000,
            output_per_mtok=1000,
            cached_read_per_mtok=1000,
            cache_write_per_mtok=1000,
            cache_write_1h_per_mtok=1000,
        )
    },
)
"""A $1 daily limit at which 1,000 tokens of the scripted model cost $1"""


def _calls(*names: str, tokens: int = 0) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[
            {
                "name": name,
                "args": {"url": "https://example.org/", "subagent_type": "researcher"},
                "id": f"c{next(_IDS)}",
            }
            for name in names
        ],
        usage_metadata={
            "input_tokens": tokens,
            "output_tokens": 0,
            "total_tokens": tokens,
        },
    )


SUBAGENT = AIMessage(
    "A pod runs containers.",
    usage_metadata={"input_tokens": 700, "output_tokens": 0, "total_tokens": 700},
)
"""The task subagent's answer, which spent 700 tokens"""


def _tools(ran: list[str]) -> list[BaseTool]:
    def tool(name: str) -> BaseTool:
        async def call(
            url: str, config: RunnableConfig, subagent_type: str = ""
        ) -> str:
            ran.append(name)
            if name == "task":
                return (
                    await ScriptedChatModel(replies=[SUBAGENT]).ainvoke(url, config)
                ).text
            return f"{name} read {url}"

        return StructuredTool.from_function(
            coroutine=call, name=name, description=f"Stands in for {name}"
        )

    return [
        tool(name)
        for name in (
            "web_search",
            "fetch_source",
            "browser_navigate",
            "task",
            "write_file",
            "write_quiz",
            "mark_quiz",
        )
    ]


async def _research(
    replies: list[AIMessage],
    quick: QuickResearchSettings | None = None,
    deep: DeepResearchSettings | None = None,
    model: ScriptedChatModel | None = None,
    spent_before: str = "0",
    spend: SpendSettings = SPEND,
    **given: object,
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], ScriptedChatModel]:
    """The state after research on replies, or by model, for a user whose other
    calls today cost spent_before, the tools that ran, the research_stopped_at_limit
    events sent and the model"""
    model = model or ScriptedChatModel(replies=replies)
    ran: list[str] = []
    quick = quick or QuickResearchSettings()
    deep = deep or DeepResearchSettings()
    usage = KeptUsage(SPEND, Decimal(spent_before))

    graph = create_agent(
        model,
        _tools(ran),
        system_prompt="You research.",
        middleware=[
            DeepResearchMiddleware(deep, None),
            ResearchLimitsMiddleware(
                quick, deep, spend, usage.run_spent, usage.spent_today
            ),
            QuickSearchLimitMiddleware(quick),
        ],
        checkpointer=InMemorySaver(),
    )
    config: RunnableConfig = {
        "configurable": {"thread_id": "t"},
        "recursion_limit": 100,
        "callbacks": [usage],
    }
    events = [
        event["data"]
        async for event in graph.astream_events(
            {"messages": [HumanMessage("What does a pod run?")], **given},
            config,
            version="v2",
        )
        if event["event"] == "on_custom_event"
        and event["name"] == "research_stopped_at_limit"
    ]
    return (await graph.aget_state(config)).values, ran, events, model


def _failed(state: dict[str, Any]) -> list[str | None]:
    return [
        message.name
        for message in state["messages"]
        if isinstance(message, ToolMessage) and message.status == "error"
    ]


def _plan(*sub_questions: str) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[
            {
                "name": "write_research_plan",
                "args": {"sub_questions": list(sub_questions), "note": "p.md"},
                "id": "plan",
            }
        ],
    )


async def test_quick_research_fails_each_search_past_the_limit_and_answers():
    state, ran, events, _ = await _research(
        [_calls("web_search", "web_search"), _calls("web_search", "web_search"), ANSWER]
    )

    assert ran == ["web_search"] * 3
    assert _failed(state) == ["web_search"]
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "searches"
    assert events == [{"limit": "searches"}]


async def test_quick_research_reads_at_most_its_page_reads_counting_each_part():
    state, ran, events, _ = await _research(
        [
            _calls("fetch_source", "fetch_source", "browser_navigate"),
            _calls("fetch_source", "browser_navigate", "fetch_source", "web_search"),
            ANSWER,
        ]
    )

    assert sorted(ran) == sorted(
        ["fetch_source"] * 3 + ["browser_navigate"] * 2 + ["web_search"]
    )
    assert _failed(state) == ["fetch_source"]
    assert state["research_limit"] == "page_reads"
    assert events == [{"limit": "page_reads"}]


async def test_quick_research_past_its_time_calls_no_tool_and_answers():
    state, ran, events, model = await _research(
        [_calls("fetch_source"), ANSWER], QuickResearchSettings(max_s=1e-6)
    )

    assert ran == []
    assert "Quick research reached its time limit" in model.requests[0][0].text
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "time"
    assert events == [{"limit": "time"}]


async def test_quick_research_stops_once_todays_spend_and_its_own_reach_the_limit():
    state, ran, events, model = await _research(
        [_calls("fetch_source", tokens=100), _calls("fetch_source"), ANSWER],
        spent_before="0.9",
    )

    assert ran == []
    assert _failed(state) == ["fetch_source", "fetch_source"]
    assert "the user's daily limit" in model.requests[1][0].text
    assert state["research_limit"] == "spend"
    assert events == [{"limit": "spend"}]


async def test_quick_research_stops_once_its_run_costs_the_users_limit():
    state, ran, events, model = await _research(
        [
            _calls("fetch_source", tokens=100),
            _calls("fetch_source", tokens=100),
            ANSWER,
        ],
        spend=SPEND.model_copy(update={"run_limit": 0.15}),
    )

    assert ran == ["fetch_source"]
    assert "cost limit for one run" not in model.requests[1][0].text
    assert "cost limit for one run" in model.requests[2][0].text
    [refused] = [
        message.text
        for message in state["messages"]
        if isinstance(message, ToolMessage) and message.status == "error"
    ]
    assert "Quick research reached the user's cost limit for one run" in refused
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "run_spend"
    assert events == [{"limit": "run_spend"}]


async def test_deep_research_whose_run_costs_the_users_limit_writes_its_report():
    state, ran, _, model = await _research(
        [
            _plan("What does a pod run?"),
            _calls("task", tokens=300),
            _calls("task", "write_file"),
            ANSWER,
        ],
        deep=DeepResearchSettings(max_rounds=3),
        spend=SPEND.model_copy(update={"run_limit": 0.9, "daily_limit": 50.0}),
        deep_research=True,
    )

    assert ran == ["task", "write_file"]
    assert _failed(state) == ["task"]
    assert "cost limit for one run" in model.requests[2][0].text
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "run_spend"
    assert state["research_round"] == 1


async def test_quick_research_stopped_at_its_time_still_writes_notes_and_quizzes():
    state, ran, events, _ = await _research(
        [
            _calls(
                "fetch_source", "web_search", "write_file", "write_quiz", "mark_quiz"
            ),
            ANSWER,
        ],
        QuickResearchSettings(max_s=1e-6),
    )

    assert sorted(ran) == ["mark_quiz", "write_file", "write_quiz"]
    assert _failed(state) == ["fetch_source", "web_search"]
    assert state["research_limit"] == "time"
    assert events == [{"limit": "time"}]


class _SlowAnswerChatModel(ScriptedChatModel):
    @override
    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        result = super()._generate(messages, *args, **kwargs)
        if not result.generations[0].message.tool_calls:
            time.sleep(1)
        return result


async def test_an_answer_whose_call_runs_past_the_time_limit_is_not_flagged():
    state, ran, events, _ = await _research(
        [_calls("fetch_source"), ANSWER],
        QuickResearchSettings(max_s=0.5),
        model=_SlowAnswerChatModel(replies=[_calls("fetch_source"), ANSWER]),
    )

    assert ran == ["fetch_source"]
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] is None
    assert events == []


async def test_quick_research_within_its_limits_has_no_subagent_and_no_flag():
    state, ran, events, model = await _research(
        [_calls("task", "fetch_source", tokens=500), ANSWER], spent_before="0.4"
    )

    assert "task" not in model.offered_tools[0]
    assert "web_search" in model.offered_tools[0]
    assert ran == ["fetch_source"]
    assert _failed(state) == ["task"]
    assert state["research_limit"] is None
    assert events == []


async def test_a_refresh_run_has_no_research_limits():
    state, ran, events, _ = await _research(
        [_calls(*["web_search"] * 4, tokens=2_000), ANSWER], refresh="src_0"
    )

    assert ran == ["web_search"] * 4
    assert state["research_limit"] is None
    assert events == []


async def test_saving_an_earlier_answer_has_no_limit_under_its_runs_cost():
    state, ran, events, model = await _research(
        [_calls(*["fetch_source"] * 6, tokens=200), ANSWER],
        QuickResearchSettings(max_s=1e-6),
        spent_before="2",
        answer_to_save="Pods run containers.",
    )

    assert ran == ["fetch_source"] * 6
    assert "quick research" not in model.requests[0][0].text
    assert state["research_limit"] is None
    assert events == []


async def test_saving_an_earlier_answer_at_its_runs_cost_only_finishes_the_note():
    state, ran, events, model = await _research(
        [_calls("fetch_source", "write_file", tokens=150), ANSWER],
        spend=SPEND.model_copy(update={"run_limit": 0.15}),
        answer_to_save="Pods run containers.",
    )

    assert ran == ["write_file"]
    assert _failed(state) == ["fetch_source"]
    assert "Saving the answer reached" not in model.requests[0][0].text
    assert (
        "Saving the answer reached the user's cost limit for one run"
        in model.requests[1][0].text
    )
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "run_spend"
    assert events == []


async def test_deep_research_at_the_spend_limit_writes_its_report_without_another_round():
    state, ran, events, model = await _research(
        [
            _plan("What does a pod run?", "Who wrote it?"),
            _calls("write_file", tokens=300),
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"url": "x", "subagent_type": "researcher"},
                        "id": "research",
                    },
                    {
                        "name": "mark_sub_question",
                        "args": {"number": 2, "status": "not_found"},
                        "id": "mark",
                    },
                ],
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 0,
                    "total_tokens": 100,
                },
            ),
            ANSWER,
        ],
        deep=DeepResearchSettings(max_rounds=3),
        spent_before="0.6",
        deep_research=True,
    )

    assert ran == ["write_file"]
    assert _failed(state) == ["task"]
    assert state["plan_marks"] == {"2": {"status": "not_found", "citation": None}}
    assert "the user's daily limit" in model.requests[3][0].text
    assert len(model.requests) == 4
    assert state["research_limit"] == "spend"
    assert state["research_round"] == 1
    assert events == []


async def test_deep_research_under_the_spend_limit_goes_on():
    state, ran, _, model = await _research(
        [_plan("What does a pod run?"), _calls("write_file", tokens=300), ANSWER],
        deep=DeepResearchSettings(max_rounds=2),
        spent_before="0.6",
        deep_research=True,
    )

    assert ran == ["write_file"]
    assert state["research_limit"] is None
    assert state["research_round"] == 2
    assert "the user's daily limit" not in model.requests[-1][0].text


async def test_deep_research_counts_its_subagents_spend():
    state, ran, _, model = await _research(
        [
            _plan("What does a pod run?"),
            _calls("task", tokens=400),
            _calls("task"),
            ANSWER,
        ],
        deep_research=True,
    )

    assert ran == ["task"]
    assert _failed(state) == ["task"]
    assert "the user's daily limit" in model.requests[2][0].text
    assert state["research_limit"] == "spend"


async def test_deep_research_whose_answer_reaches_the_spend_limit_starts_no_round():
    answer = AIMessage(
        ANSWER.text,
        usage_metadata={
            "input_tokens": 1_000,
            "output_tokens": 0,
            "total_tokens": 1_000,
        },
    )
    state, _, _, model = await _research(
        [_plan("What does a pod run?"), answer, ANSWER],
        deep=DeepResearchSettings(max_rounds=3),
        deep_research=True,
    )

    assert len(model.requests) == 2
    assert state["research_limit"] == "spend"
    assert state["research_round"] == 1
