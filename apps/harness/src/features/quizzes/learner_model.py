from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from fsrs import Card, Rating, Scheduler, State
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import LearnerSettings
from src.features.quizzes.repository import list_topic_cards, review_topic_card
from src.features.quizzes.schemas import TopicCardWrite


class Level(StrEnum):
    new = "new"
    known = "known"
    fading = "fading"


class TopicLevel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    topic: str
    """The topic's label"""

    level: Level
    """How well the user knows it now"""


def topic_key(topic: str) -> str:
    """The label a topic is kept under, trimmed and lowercased"""
    return topic.strip().lower()


def _scheduler(settings: LearnerSettings) -> Scheduler:
    """FSRS aiming at known_retrievability, without fuzz"""
    return Scheduler(
        desired_retention=settings.known_retrievability, enable_fuzzing=False
    )


def _card(card: TopicCardWrite) -> Card:
    """The FSRS card a saved card holds"""
    return Card(
        state=State(card.state),
        step=card.step,
        stability=card.stability,
        difficulty=card.difficulty,
        due=card.due,
        last_review=card.last_review,
    )


def _reviewed(
    card: TopicCardWrite | None, passed: bool, at: datetime, settings: LearnerSettings
) -> TopicCardWrite:
    """card, a new one for none, reviewed with Good on a pass and Again on a fail"""
    reviewed, _ = _scheduler(settings).review_card(
        Card() if card is None else _card(card),
        Rating.Good if passed else Rating.Again,
        at,
    )
    return TopicCardWrite(
        state=reviewed.state,
        step=reviewed.step,
        stability=reviewed.stability,
        difficulty=reviewed.difficulty,
        due=reviewed.due,
        last_review=reviewed.last_review,
    )


async def record_quiz(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    topic: str,
    passed: bool,
    at: datetime,
    settings: LearnerSettings,
) -> None:
    """Reviews the user's FSRS card on topic with a marked quiz's result"""
    await review_topic_card(
        sessions,
        user_id,
        topic_key(topic),
        lambda card: _reviewed(card, passed, at, settings),
    )


async def get_levels(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    topics: Sequence[str] | None,
    now: datetime,
    settings: LearnerSettings,
) -> list[TopicLevel]:
    """Each of topics' level now, or of every topic the user has a card on, up to
    max_listed_topics, for none: new with no card, known while FSRS's retrievability
    is above known_retrievability, else fading"""
    keys = None if topics is None else [topic_key(topic) for topic in topics]
    cards = {
        card.topic: card
        for card in await list_topic_cards(
            sessions, user_id, keys, settings.max_listed_topics
        )
    }
    scheduler = _scheduler(settings)
    return [
        TopicLevel(
            topic=topic,
            level=Level.new
            if topic not in cards
            else Level.known
            if scheduler.get_card_retrievability(_card(cards[topic]), now)
            > settings.known_retrievability
            else Level.fading,
        )
        for topic in (list(cards) if keys is None else keys)
    ]
