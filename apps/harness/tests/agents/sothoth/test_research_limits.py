import time
from itertools import count
from typing import Any, override

from langchain.agents import create_agent
from langchain_core.callbacks import UsageMetadataCallbackHandler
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
from src.core.config import DeepResearchSettings, QuickResearchSettings
from tests.conftest import ScriptedChatModel

_IDS = count()
"""Numbers each tool call apart"""

ANSWER = AIMessage("Pods run containers. I couldn't cover who wrote the first one.")


def _calls(*names: str, tokens: int = 0) -> AIMessage:
    return AIMessage(
        "",
        response_metadata={"model_name": "scripted"},
        tool_calls=[
            {
                "name": name,
                "args": {"url": "https://example.org/"},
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
    response_metadata={"model_name": "scripted"},
    usage_metadata={"input_tokens": 700, "output_tokens": 0, "total_tokens": 700},
)
"""The task subagent's answer, which spent 700 tokens"""


def _tools(ran: list[str]) -> list[BaseTool]:
    def tool(name: str) -> BaseTool:
        async def call(url: str, config: RunnableConfig) -> str:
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
    **given: object,
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], ScriptedChatModel]:
    """The state after research on replies, or by model, the tools that ran, the
    research_stopped_at_limit events sent and the model"""
    model = model or ScriptedChatModel(replies=replies)
    ran: list[str] = []
    quick = quick or QuickResearchSettings()
    deep = deep or DeepResearchSettings()
    usage = UsageMetadataCallbackHandler()
    graph = create_agent(
        model,
        _tools(ran),
        system_prompt="You research.",
        middleware=[
            DeepResearchMiddleware(deep, None),
            ResearchLimitsMiddleware(quick, deep, usage),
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


async def test_quick_research_has_no_token_limit():
    state, ran, events, _ = await _research(
        [_calls("web_search", tokens=1_000_000), ANSWER]
    )

    assert ran == ["web_search"]
    assert state["research_tokens"] == 1_000_000
    assert state["research_limit"] is None
    assert events == []


async def test_quick_research_past_its_time_calls_no_tool_and_answers():
    state, ran, events, model = await _research(
        [_calls("fetch_source"), ANSWER], QuickResearchSettings(max_s=1e-6)
    )

    assert ran == []
    assert "Quick research reached its time limit" in model.requests[0][0].text
    assert state["messages"][-1].text == ANSWER.text
    assert state["research_limit"] == "time"
    assert events == [{"limit": "time"}]


async def test_quick_research_within_its_limits_has_no_subagent_and_no_flag():
    state, ran, events, model = await _research(
        [_calls("task", "fetch_source"), ANSWER]
    )

    assert "task" not in model.offered_tools[0]
    assert "web_search" in model.offered_tools[0]
    assert ran == ["fetch_source"]
    assert _failed(state) == ["task"]
    assert state["research_limit"] is None
    assert events == []


async def test_a_refresh_run_has_no_research_limits():
    state, ran, events, _ = await _research(
        [_calls(*["web_search"] * 4, tokens=60_000), ANSWER], refresh="src_0"
    )

    assert ran == ["web_search"] * 4
    assert state["research_limit"] is None
    assert events == []


async def test_deep_research_past_its_tokens_writes_its_report_without_another_round():
    plan = AIMessage(
        "",
        tool_calls=[
            {
                "name": "write_research_plan",
                "args": {
                    "sub_questions": ["What does a pod run?", "Who wrote it?"],
                    "note": "kubernetes/pods.md",
                },
                "id": "plan",
            }
        ],
    )
    state, ran, events, model = await _research(
        [
            plan,
            _calls("web_search", tokens=900),
            AIMessage(
                "",
                tool_calls=[
                    {"name": "fetch_source", "args": {"url": "x"}, "id": "read"},
                    {
                        "name": "mark_sub_question",
                        "args": {"number": 2, "status": "not_found"},
                        "id": "mark",
                    },
                ],
                response_metadata={"model_name": "scripted"},
                usage_metadata={
                    "input_tokens": 200,
                    "output_tokens": 0,
                    "total_tokens": 200,
                },
            ),
            ANSWER,
        ],
        deep=DeepResearchSettings(max_tokens=1_000, max_rounds=3),
        deep_research=True,
    )

    assert ran == ["web_search"]
    assert _failed(state) == ["fetch_source"]
    assert state["plan_marks"] == {"2": {"status": "not_found", "citation": None}}
    assert "Deep research reached its token or time limit" in model.requests[3][0].text
    assert len(model.requests) == 4
    assert state["research_limit"] == "tokens"
    assert state["research_round"] == 1
    assert events == []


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


async def test_saving_an_earlier_answer_has_no_research_limits():
    state, ran, events, model = await _research(
        [_calls(*["fetch_source"] * 6), ANSWER],
        answer_to_save="Pods run containers.",
    )

    assert ran == ["fetch_source"] * 6
    assert "quick research" not in model.requests[0][0].text
    assert state["research_limit"] is None
    assert events == []


async def test_deep_research_counts_its_subagents_tokens():
    plan = AIMessage(
        "",
        tool_calls=[
            {
                "name": "write_research_plan",
                "args": {"sub_questions": ["What does a pod run?"], "note": "p.md"},
                "id": "plan",
            }
        ],
    )
    state, ran, _, model = await _research(
        [plan, _calls("task", tokens=400), _calls("fetch_source"), ANSWER],
        deep=DeepResearchSettings(max_tokens=1_000),
        deep_research=True,
    )

    assert ran == ["task"]
    assert state["research_tokens"] == 1_100
    assert _failed(state) == ["fetch_source"]
    assert "Deep research reached its token or time limit" in model.requests[2][0].text
    assert state["research_limit"] == "tokens"


async def test_deep_research_whose_answer_crosses_its_tokens_starts_no_further_round():
    plan = AIMessage(
        "",
        tool_calls=[
            {
                "name": "write_research_plan",
                "args": {"sub_questions": ["What does a pod run?"], "note": "p.md"},
                "id": "plan",
            }
        ],
    )
    answer = AIMessage(
        ANSWER.text,
        response_metadata={"model_name": "scripted"},
        usage_metadata={
            "input_tokens": 1_000,
            "output_tokens": 0,
            "total_tokens": 1_000,
        },
    )
    state, _, _, model = await _research(
        [plan, answer, ANSWER],
        deep=DeepResearchSettings(max_tokens=1_000, max_rounds=3),
        deep_research=True,
    )

    assert len(model.requests) == 2
    assert state["research_limit"] == "tokens"
    assert state["research_round"] == 1
