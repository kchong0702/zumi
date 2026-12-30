from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from src.agents.learner import (
    LearnerMiddleware,
    Level,
    SeenHow,
    get_levels,
    record_claim,
    record_quiz,
    record_seen,
)
from src.core.config import LearnerSettings
from tests.conftest import USER, RememberingStore, ScriptedChatModel, topic_tags

SETTINGS = LearnerSettings()
START = datetime(2026, 12, 1, 9, tzinfo=UTC)


async def _level(store: InMemoryStore, topic: str, now: datetime) -> Level:
    [level] = await get_levels(
        store, UUID(USER), [topic], now, SETTINGS, thread_id=None
    )
    return level.level


async def test_a_topic_is_new_until_a_passed_quiz_makes_it_known_and_it_fades_over_time():
    store = InMemoryStore()
    assert await _level(store, "FSRS", START) == Level.new
    await record_quiz(store, UUID(USER), "FSRS", True, START, SETTINGS, None, uuid4())
    assert await _level(store, "fsrs ", START + timedelta(hours=1)) == Level.known
    assert await _level(store, "FSRS", START + timedelta(days=60)) == Level.fading


async def test_a_claim_makes_a_topic_claimed_and_only_a_quiz_answer_changes_it_after():
    store = InMemoryStore()
    await record_seen(
        store, UUID(USER), "Kubernetes", SeenHow.read, START, SETTINGS, thread_id=None
    )
    assert await _level(store, "Kubernetes", START) == Level.new
    await record_claim(store, UUID(USER), "Kubernetes", START)
    assert await _level(store, "Kubernetes", START) == Level.claimed
    later = START + timedelta(minutes=5)
    await record_quiz(
        store, UUID(USER), "Kubernetes", False, later, SETTINGS, None, uuid4()
    )
    assert await _level(store, "Kubernetes", later) == Level.new
    await record_quiz(
        store, UUID(USER), "Kubernetes", True, later, SETTINGS, None, uuid4()
    )
    assert await _level(store, "Kubernetes", later) == Level.known


async def test_asking_again_soon_without_a_pass_rephrases_and_after_a_gap_recaps():
    store = InMemoryStore()
    user = UUID(USER)
    await record_seen(
        store, user, "Pods", SeenHow.asked, START, SETTINGS, thread_id="a"
    )
    soon = START + timedelta(days=1)
    [level] = await get_levels(store, user, ["Pods"], soon, SETTINGS, thread_id="b")
    assert level.repeat == "rephrase"
    await record_seen(store, user, "Pods", SeenHow.asked, soon, SETTINGS, thread_id="b")
    await record_quiz(
        store, user, "Pods", True, soon + timedelta(hours=1), SETTINGS, None, uuid4()
    )
    [level] = await get_levels(
        store, user, ["Pods"], soon + timedelta(hours=2), SETTINGS, thread_id="c"
    )
    assert level.repeat is None
    [level] = await get_levels(
        store, user, ["Pods"], soon + timedelta(days=30), SETTINGS, thread_id="c"
    )
    assert level.repeat == "recap"
    item = await store.aget(("learner", USER), "pods")
    assert item is not None
    assert item.value["repeats"] == [
        {
            "at": soon.isoformat().replace("+00:00", "Z"),
            "kind": "rephrase",
            "passed_after": True,
        }
    ]


async def test_a_quiz_result_gives_memory_a_one_line_copy():
    memory = RememberingStore()
    await record_quiz(
        InMemoryStore(), UUID(USER), "FSRS", False, START, SETTINGS, memory, uuid4()
    )
    assert [text for _, text in memory.retained] == [
        "Quiz result: the user failed a question on FSRS on 2026-12-01."
    ]


def _sothoth(model: ScriptedChatModel, tagger: ScriptedChatModel, store: InMemoryStore):
    return create_agent(
        model,
        [],
        system_prompt="You are a research agent.",
        middleware=[
            LearnerMiddleware(
                store, UUID(USER), lambda: tagger, SETTINGS, claims=True, explains=True
            )
        ],
        checkpointer=InMemorySaver(),
    )


def _system(model: ScriptedChatModel, request: int) -> str:
    return next(m.text for m in model.requests[request] if m.type == "system")


async def test_the_research_agent_is_told_a_new_topic_in_full_and_a_known_one_short():
    store = InMemoryStore()
    model = ScriptedChatModel(replies=[AIMessage("Answer.")])
    tagger = ScriptedChatModel(replies=[topic_tags(["FSRS"])])
    graph = _sothoth(model, tagger, store)
    config = {"configurable": {"thread_id": "t"}}
    await graph.ainvoke({"messages": [HumanMessage("What is FSRS?")]}, config)
    assert "- FSRS: new" in _system(model, 0)
    assert "a full explanation" in _system(model, 0)
    await record_quiz(
        store, UUID(USER), "FSRS", True, datetime.now(UTC), SETTINGS, None, uuid4()
    )
    await graph.ainvoke({"messages": [HumanMessage("FSRS again?")]}, config)
    assert "- FSRS: known, last explained at: new" in _system(model, 1)
    assert "FSRS" in tagger.requests[1][0].text


async def test_a_follow_up_in_the_same_chat_is_no_repeat_but_one_in_another_chat_is():
    store = InMemoryStore()
    model = ScriptedChatModel(replies=[AIMessage("Answer.")] * 3)
    tagger = ScriptedChatModel(replies=[topic_tags(["Pods"])] * 3)
    graph = _sothoth(model, tagger, store)
    chat = {"configurable": {"thread_id": "chat"}}
    await graph.ainvoke({"messages": [HumanMessage("What is a Pod?")]}, chat)
    await graph.ainvoke({"messages": [HumanMessage("And how do I run one?")]}, chat)
    assert "- Pods: new, last explained at: new" in _system(model, 1)
    other = {"configurable": {"thread_id": "other"}}
    await graph.ainvoke({"messages": [HumanMessage("What is a Pod?")]}, other)
    assert "- Pods: new, repeat: rephrase, last explained at: new" in _system(model, 2)


async def test_a_topic_the_user_says_they_know_is_claimed_without_telling_zumi_levels():
    store = InMemoryStore()
    model = ScriptedChatModel(replies=[AIMessage("Nice.")])
    tagger = ScriptedChatModel(replies=[topic_tags(["Kubernetes"], ["Kubernetes"])])
    graph = create_agent(
        model,
        [],
        system_prompt="You are Zumi.",
        middleware=[
            LearnerMiddleware(
                store, UUID(USER), lambda: tagger, SETTINGS, claims=True, explains=False
            )
        ],
    )
    await graph.ainvoke({"messages": [HumanMessage("I know Kubernetes from work")]})
    assert await _level(store, "Kubernetes", datetime.now(UTC)) == Level.claimed
    assert _system(model, 0) == "You are Zumi."


async def test_a_turn_goes_on_without_levels_when_tagging_fails():
    store = InMemoryStore()
    model = ScriptedChatModel(replies=[AIMessage("Answer.")])

    def failing() -> ScriptedChatModel:
        raise httpx.ConnectError("down")

    graph = create_agent(
        model,
        [],
        system_prompt="You are a research agent.",
        middleware=[
            LearnerMiddleware(
                store, UUID(USER), failing, SETTINGS, claims=True, explains=True
            )
        ],
    )
    result = await graph.ainvoke({"messages": [HumanMessage("What is FSRS?")]})
    assert result["messages"][-1].text == "Answer."
    assert _system(model, 0) == "You are a research agent."
