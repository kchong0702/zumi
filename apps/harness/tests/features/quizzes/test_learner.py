from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import LearnerSettings
from src.features.quizzes.learner_model import (
    Level,
    TopicLevel,
    get_levels,
    record_quiz,
)
from tests.conftest import DATABASE_URL, USER

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not DATABASE_URL, reason="ZUMI_HARNESS_TEST_DATABASE_URL is not set"
    ),
]

SETTINGS = LearnerSettings()
START = datetime(2026, 12, 1, 9, tzinfo=UTC)


async def _level(
    sessions: async_sessionmaker[AsyncSession], topic: str, now: datetime
) -> Level:
    [level] = await get_levels(sessions, UUID(USER), [topic], now, SETTINGS)
    return level.level


async def test_a_topic_is_new_until_a_passed_quiz_makes_it_known_and_it_fades_over_time(
    sessions: async_sessionmaker[AsyncSession],
):
    assert await _level(sessions, "FSRS", START) == Level.new
    await record_quiz(sessions, UUID(USER), " FSRS ", True, START, SETTINGS)
    assert await _level(sessions, "fsrs", START + timedelta(hours=1)) == Level.known
    assert await _level(sessions, "FSRS", START + timedelta(days=60)) == Level.fading


async def test_a_failed_quiz_fades_by_the_next_day_until_a_pass(
    sessions: async_sessionmaker[AsyncSession],
):
    await record_quiz(sessions, UUID(USER), "Pods", False, START, SETTINGS)
    later = START + timedelta(days=1)
    assert await _level(sessions, "Pods", later) == Level.fading
    await record_quiz(sessions, UUID(USER), "Pods", True, later, SETTINGS)
    assert await _level(sessions, "Pods", later) == Level.known


async def test_a_topic_failed_after_it_was_known_fades_at_once(
    sessions: async_sessionmaker[AsyncSession],
):
    await record_quiz(sessions, UUID(USER), "Raft", True, START, SETTINGS)
    later = START + timedelta(days=1)
    assert await _level(sessions, "Raft", later) == Level.known

    await record_quiz(sessions, UUID(USER), "Raft", False, later, SETTINGS)

    assert await _level(sessions, "Raft", later + timedelta(minutes=1)) == Level.fading


async def test_every_topic_with_a_marked_quiz_is_listed_and_only_the_users_own(
    sessions: async_sessionmaker[AsyncSession],
):
    await record_quiz(sessions, UUID(USER), "Pods", True, START, SETTINGS)
    await record_quiz(sessions, UUID(USER), "Kubernetes", True, START, SETTINGS)
    await record_quiz(sessions, UUID(int=7), "Raft", True, START, SETTINGS)

    assert await get_levels(
        sessions, UUID(USER), None, START + timedelta(hours=1), SETTINGS
    ) == [
        TopicLevel(topic="kubernetes", level=Level.known),
        TopicLevel(topic="pods", level=Level.known),
    ]
