from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from src.app.auth import verified_claims
from src.app.types import Claims
from src.infrastructure.persistence import DueSource, SourceCheckStatus
from src.infrastructure.sources import CheckMethod, SourceChecker

router = APIRouter()


class CheckedSource(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    source_id: str
    """The checked snapshot"""

    status: SourceCheckStatus
    """What the check found: unchanged, changed, unreadable or outdated"""

    decided_by: CheckMethod | None
    """How it told, none when the source couldn't be read"""

    changed_to: str | None
    """The id the source's text has now, when it changed"""

    interval_days: int
    """How many days the check waits for the next"""

    next_check_at: datetime
    """When the source is due a check again, or now, a refresh run, when it changed"""


def source_checker(request: Request) -> SourceChecker:
    """What checks the sources users' notes cite"""
    return request.app.state.source_checker


@router.get("/sources/due")
async def due_sources(
    claims: Annotated[Claims, Depends(verified_claims)],
    checker: Annotated[SourceChecker, Depends(source_checker)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[DueSource]:
    """The snapshots the caller's notes cite that are due a check, or a refresh run
    when their status is changed, longest due first"""
    return await checker.due(claims.user_id, limit)


@router.post("/sources/{source_id}/check")
async def check_source(
    source_id: Annotated[str, Path(pattern=r"^src_[0-9a-f]{12}$")],
    claims: Annotated[Claims, Depends(verified_claims)],
    checker: Annotated[SourceChecker, Depends(source_checker)],
) -> CheckedSource:
    """Checks, without a model, whether the source of a snapshot the caller's notes
    cite still has its text, and records when to check it next; 404 when the ledger
    keeps no text of it"""
    checked = await checker.check(claims.user_id, source_id)
    if checked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No kept text of {source_id}")
    check, decided_by = checked
    return CheckedSource(
        source_id=check.source_id,
        status=check.status,
        decided_by=decided_by,
        changed_to=check.changed_to,
        interval_days=check.interval_days,
        next_check_at=check.next_check_at,
    )
