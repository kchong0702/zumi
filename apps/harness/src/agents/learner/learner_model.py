from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from fsrs import Card, Rating, Scheduler
from langgraph.store.base import BaseStore
from pydantic import BaseModel, ConfigDict

from src.agents.memory import MemoryStore
from src.core.config import LearnerSettings


class Level(StrEnum):
    new = "new"
    claimed = "claimed"
    known = "known"
    fading = "fading"


class RepeatKind(StrEnum):
    recap = "recap"
    rephrase = "rephrase"


class SeenHow(StrEnum):
    asked = "asked"
    read = "read"
    page = "page"


class Seen(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    at: datetime
    """When the user met the topic"""

    how: SeenHow
    """Whether they asked about it, read a page on it or have a page on it"""

    thread_id: str | None = None
    """The chat they asked about it in, none outside a chat"""


class QuizResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    at: datetime
    """When the user answered"""

    passed: bool
    """Whether the answer was right"""


class Repeat(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    at: datetime
    """When the user asked about the topic again"""

    kind: RepeatKind
    """recap after a long gap, rephrase soon after with no quiz passed since"""

    passed_after: bool = False
    """Whether the user passed a quiz on the topic after it"""


class Explained(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    at: datetime
    """When the research agent was asked to explain the topic"""

    level: Level
    """The level it was told to explain it at"""

    repeat: RepeatKind | None
    """The repeat it was told the question was, none for a first question"""


class TopicRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    topic: str
    """The topic's name as first tagged"""

    card: dict[str, int | float | str | None] | None = None
    """The FSRS card of the topic's quiz answers, none before the first"""

    last_quiz: QuizResult | None = None
    """The latest quiz or check answer on the topic"""

    claimed_at: datetime | None = None
    """When the user last said they know the topic"""

    seen: tuple[Seen, ...] = ()
    """The latest times the user met the topic, oldest first"""

    explained: Explained | None = None
    """How the topic was last explained"""

    repeats: tuple[Repeat, ...] = ()
    """The latest questions on the topic that were repeats, oldest first"""


class TopicLevel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    topic: str
    """The topic's name"""

    level: Level
    """How well the user knows it now"""

    repeat: RepeatKind | None
    """What kind of repeat asking it now is, none when it isn't one"""

    explained: Explained | None
    """How it was last explained"""


def _namespace(user_id: UUID) -> tuple[str, ...]:
    """The store namespace that holds the user's topics"""
    return ("learner", str(user_id))


def _key(topic: str) -> str:
    """The store key of a topic, its name trimmed and casefolded"""
    return topic.strip().casefold()


def _scheduler(settings: LearnerSettings) -> Scheduler:
    """FSRS aiming at known_retrievability, without fuzz"""
    return Scheduler(
        desired_retention=settings.known_retrievability, enable_fuzzing=False
    )


async def _record(store: BaseStore, user_id: UUID, topic: str) -> TopicRecord:
    """The user's record of topic, empty when there is none"""
    item = await store.aget(_namespace(user_id), _key(topic))
    if item is None:
        return TopicRecord(topic=topic.strip())
    return TopicRecord.model_validate(item.value)


async def _put(store: BaseStore, user_id: UUID, record: TopicRecord) -> None:
    """Saves record as the user's record of its topic"""
    await store.aput(
        _namespace(user_id), _key(record.topic), record.model_dump(mode="json")
    )


def _level(record: TopicRecord, now: datetime, settings: LearnerSettings) -> Level:
    """Known or fading after a passed last quiz, by FSRS's retrievability now, else
    claimed when the user said they know it since, else new"""
    if record.last_quiz is not None and record.last_quiz.passed and record.card:
        retrievability = _scheduler(settings).get_card_retrievability(
            Card.from_dict(record.card), now
        )
        if retrievability >= settings.known_retrievability:
            return Level.known
        return Level.fading
    if record.claimed_at is not None and (
        record.last_quiz is None or record.claimed_at > record.last_quiz.at
    ):
        return Level.claimed
    return Level.new


def _repeat(
    record: TopicRecord,
    now: datetime,
    settings: LearnerSettings,
    thread_id: str | None,
) -> RepeatKind | None:
    """recap when the topic was last seen repeat_gap_days or more ago, rephrase when
    sooner in another chat than thread_id with no quiz passed since, none when never
    seen"""
    if not record.seen:
        return None
    last = record.seen[-1].at
    if now - last >= timedelta(days=settings.repeat_gap_days):
        return RepeatKind.recap
    if thread_id is not None and record.seen[-1].thread_id == thread_id:
        return None
    if (
        record.last_quiz is None
        or not record.last_quiz.passed
        or record.last_quiz.at < last
    ):
        return RepeatKind.rephrase
    return None


async def record_quiz(
    store: BaseStore,
    user_id: UUID,
    topic: str,
    passed: bool,
    at: datetime,
    settings: LearnerSettings,
    memory: MemoryStore | None,
    run_id: UUID,
) -> None:
    """Reviews the topic's FSRS card with the user's quiz or check answer, marks its
    earlier repeats passed after on a pass, and gives memory a one-line copy, which
    costs run_id"""
    record = await _record(store, user_id, topic)
    card, _ = _scheduler(settings).review_card(
        Card() if record.card is None else Card.from_dict(record.card),
        Rating.Good if passed else Rating.Again,
        at,
    )
    await _put(
        store,
        user_id,
        record.model_copy(
            update={
                "card": card.to_dict(),
                "last_quiz": QuizResult(at=at, passed=passed),
                "repeats": tuple(
                    repeat.model_copy(update={"passed_after": True})
                    if passed and repeat.at <= at
                    else repeat
                    for repeat in record.repeats
                ),
            }
        ),
    )
    if memory is not None:
        await memory.retain(
            user_id,
            run_id,
            f"quiz:{_key(topic)}:{at.isoformat()}",
            f"Quiz result: the user {'passed' if passed else 'failed'} a question "
            f"on {record.topic} on {at.date().isoformat()}.",
        )


async def record_seen(
    store: BaseStore,
    user_id: UUID,
    topic: str,
    how: SeenHow,
    at: datetime,
    settings: LearnerSettings,
    *,
    thread_id: str | None,
) -> None:
    """Logs that the user met the topic, in the chat thread_id; a question also logs
    how it is explained and whether it is a repeat"""
    record = await _record(store, user_id, topic)
    update: dict[str, object] = {
        "seen": (*record.seen, Seen(at=at, how=how, thread_id=thread_id))[
            -settings.max_log :
        ]
    }
    if how == SeenHow.asked:
        repeat = _repeat(record, at, settings, thread_id)
        update["explained"] = Explained(
            at=at, level=_level(record, at, settings), repeat=repeat
        )
        if repeat is not None:
            update["repeats"] = (*record.repeats, Repeat(at=at, kind=repeat))[
                -settings.max_log :
            ]
    await _put(store, user_id, record.model_copy(update=update))


async def record_claim(
    store: BaseStore, user_id: UUID, topic: str, at: datetime
) -> None:
    """Notes that the user said they know the topic"""
    record = await _record(store, user_id, topic)
    await _put(store, user_id, record.model_copy(update={"claimed_at": at}))


async def get_levels(
    store: BaseStore,
    user_id: UUID,
    topics: Sequence[str] | None,
    now: datetime,
    settings: LearnerSettings,
    *,
    thread_id: str | None,
) -> list[TopicLevel]:
    """Each of topics' level now, whether asking it now in the chat thread_id is a
    repeat, and how it was last explained; every topic the user has, up to
    max_listed_topics, for none"""
    records = (
        [
            TopicRecord.model_validate(item.value)
            for item in await store.asearch(
                _namespace(user_id), limit=settings.max_listed_topics
            )
        ]
        if topics is None
        else [await _record(store, user_id, topic) for topic in topics]
    )
    return [
        TopicLevel(
            topic=record.topic,
            level=_level(record, now, settings),
            repeat=_repeat(record, now, settings, thread_id),
            explained=record.explained,
        )
        for record in records
    ]
