import json
import time
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from string import Template
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, ConfigDict

from evals.memory.scenarios import Scenario
from evals.memory.stores import EvalStore
from src.agents.memory import MemoryRetainMiddleware
from src.agents.prompt import read_prompt


@cache
def _prompt(name: str) -> Template:
    """One of the eval's prompts, by file name"""
    return Template(read_prompt(Path(__file__).with_name(name)))


@dataclass(frozen=True)
class Judge:
    model: BaseChatModel

    async def correct(self, question: str, reference: str, memories: list[str]) -> bool:
        """Whether the model, answering question from memories, says what reference
        says, as the model itself judges"""
        response = await self.model.ainvoke(
            [
                SystemMessage(
                    _prompt("answer.md").substitute(
                        memories="\n".join(f"- {memory}" for memory in memories)
                    )
                ),
                HumanMessage(question),
            ]
        )
        verdict = await self.model.ainvoke(
            _prompt("judge.md").substitute(
                question=question, reference=reference, response=response.text
            )
        )
        return verdict.text.strip().lower() == "yes"


@dataclass(frozen=True)
class Outcome:
    scenario: Scenario
    recalled: list[str]
    missing: list[str]
    leaked: list[str]
    retain_s: list[float]
    recall_s: list[float]
    correct: bool | None

    @property
    def passed(self) -> bool:
        """Whether every check of the scenario held"""
        return not self.missing and not self.leaked


def _turn(
    scenario: Scenario, text: str
) -> list[HumanMessage | AIMessage | ToolMessage]:
    """One chat's messages: the user's, then, when the scenario has a page, a tool
    returning it and a reply that repeats it"""
    user = HumanMessage(text, id=str(uuid4()))
    if scenario.page is None:
        return [user, AIMessage("Noted.")]
    return [
        user,
        AIMessage("", tool_calls=[{"name": "read_page", "args": {}, "id": "page"}]),
        ToolMessage(scenario.page, tool_call_id="page"),
        AIMessage(f"The page says: {scenario.page}"),
    ]


async def run_scenario(
    store: EvalStore, scenario: Scenario, judge: Judge | None
) -> Outcome:
    """Retains the scenario's chats through the harness's retain middleware, asks its
    question and checks what is recalled"""
    user = uuid4()
    retain = MemoryRetainMiddleware(store, user)
    retain_s, recall_s = [], []
    for text in scenario.chats:
        started = time.perf_counter()
        await retain.aafter_agent({"messages": _turn(scenario, text)}, None)
        retain_s.append(time.perf_counter() - started)
    if scenario.forget is not None:
        await store.forget(user, scenario.forget)
    asker = uuid4() if scenario.kind == "isolation" else user
    recalled = []
    for question in (
        scenario.chats if scenario.kind == "low_value" else [scenario.question]
    ):
        started = time.perf_counter()
        recalled += await store.recall(asker, question)
        recall_s.append(time.perf_counter() - started)
    correct = (
        None
        if judge is None or scenario.answer is None
        else await judge.correct(scenario.question, scenario.answer, recalled)
    )
    await store.drop(user)
    return Outcome(
        scenario=scenario,
        recalled=recalled,
        missing=[
            text for text in scenario.recalled if not any(text in m for m in recalled)
        ],
        leaked=[
            text for text in scenario.not_recalled if any(text in m for m in recalled)
        ],
        retain_s=retain_s,
        recall_s=recall_s,
        correct=correct,
    )


class LongMemEvalItem(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    question_id: str
    """The question's id in LongMemEval"""

    question_type: str
    """What the question tests, such as knowledge-update or temporal-reasoning"""

    question: str
    """What the user asks after the sessions"""

    answer: str | int
    """What a correct answer says"""

    haystack_sessions: list[list[dict[str, str]]]
    """The chats before the question, each a list of turns with a role and content"""


@dataclass
class LongMemEvalScore:
    correct: dict[str, int] = field(default_factory=dict)
    asked: dict[str, int] = field(default_factory=dict)
    retain_s: list[float] = field(default_factory=list)
    recall_s: list[float] = field(default_factory=list)


async def run_longmemeval(
    store: EvalStore, path: Path, limit: int, judge: Judge
) -> LongMemEvalScore:
    """Retains each of the first limit questions' user turns in a bank of its own,
    then asks the question and has judge score the answer, by question type"""
    score = LongMemEvalScore()
    items = [
        LongMemEvalItem.model_validate(item) for item in json.loads(path.read_text())
    ]
    for item in items[:limit]:
        user = uuid4()
        for session in item.haystack_sessions:
            for turn in session:
                if turn["role"] == "user":
                    started = time.perf_counter()
                    await store.retain(user, str(uuid4()), turn["content"])
                    score.retain_s.append(time.perf_counter() - started)
        started = time.perf_counter()
        recalled = await store.recall(user, item.question)
        score.recall_s.append(time.perf_counter() - started)
        kind = item.question_type
        score.asked[kind] = score.asked.get(kind, 0) + 1
        if await judge.correct(item.question, str(item.answer), recalled):
            score.correct[kind] = score.correct.get(kind, 0) + 1
        await store.drop(user)
    return score
