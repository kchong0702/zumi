from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from src.agents.learner import TopicLevel, get_levels
from src.app.auth import verified_claims
from src.app.types import Claims

router = APIRouter(prefix="/learner")


@router.get("/topics")
async def topic_levels(
    request: Request, claims: Annotated[Claims, Depends(verified_claims)]
) -> list[TopicLevel]:
    """How well the caller knows each of their topics now"""
    return await get_levels(
        request.app.state.learner_store,
        claims.user_id,
        None,
        datetime.now(UTC),
        request.app.state.learner,
        thread_id=None,
    )
