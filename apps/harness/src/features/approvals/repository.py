from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ag_ui.core import EventType, ResumeEntry
from pydantic import JsonValue
from sqlalchemy import ColumnElement, Row, and_, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.features.approvals.constants import ACTION_RAN
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import Approval
from src.features.approvals.target import load_target
from src.features.runs.models import Run, RunEvent
from src.features.runs.selects import COUNTS_AS_LATEST, page_start

_STARTS = and_(COUNTS_AS_LATEST, Run.input["resume"][0].is_(None))
"""Whether a run starts anew instead of answering, which settles what still waits"""

_NEVER = literal_column("'infinity'::timestamptz")
"""A time after every run"""


def _told(
    run: Row, event: dict[str, JsonValue], expires_after: timedelta
) -> list[Approval]:
    """The actions the run's event says it asked about or ran without asking"""
    if event["type"] == EventType.CUSTOM:
        action = event["value"]
        found = [(f"{run.id}/{action['tool_call_id']}", action, action["status"])]
    else:
        found = [
            (
                interrupt["id"],
                interrupt["metadata"]["langgraph"]["raw"],
                ApprovalStatus.waiting,
            )
            for interrupt in event.get("outcome", {}).get("interrupts", [])
            if interrupt["reason"] == "tool_call"
        ]
    return [
        Approval(
            id=approval_id,
            run_id=run.id,
            tool_call_id=action["tool_call_id"],
            tool=action["name"],
            args=action["args"],
            target=load_target(action["description"]),
            question=action.get("question"),
            status=status,
            expires_at=run.finished_at + expires_after
            if status == ApprovalStatus.waiting
            else None,
        )
        for approval_id, action, status in found
    ]


def _settled(
    approval: Approval, created_at: datetime, answers: Sequence[ResumeEntry]
) -> Approval:
    """The approval once a run with answers was created at created_at"""
    if approval.status != ApprovalStatus.waiting:
        return approval
    if not answers:
        return approval.model_copy(
            update={
                "status": ApprovalStatus.replaced
                if created_at < approval.expires_at
                else ApprovalStatus.expired
            }
        )
    for answer in answers:
        if answer.interrupt_id != approval.id:
            continue
        if answer.payload["type"] == "edit":
            return approval.model_copy(
                update={
                    "status": ApprovalStatus.allowed,
                    "args": answer.payload["edited_action"]["args"],
                }
            )
        return approval.model_copy(
            update={
                "status": ApprovalStatus.denied
                if answer.payload["type"] == "reject"
                else ApprovalStatus.allowed
            }
        )
    return approval


def _added(approvals: list[Approval], told: Approval) -> list[Approval]:
    """approvals with told, unless it is there already: a provider's question joins the
    call the user allowed, and a call they were asked about isn't told of again"""
    if any(approval.id == told.id for approval in approvals):
        return approvals
    same_call = [
        approval
        for approval in approvals
        if (approval.tool_call_id, approval.args) == (told.tool_call_id, told.args)
    ]
    if told.status != ApprovalStatus.waiting:
        return approvals if same_call else [*approvals, told]
    allowed = [
        approval for approval in same_call if approval.status == ApprovalStatus.allowed
    ]
    if told.question is None or not allowed:
        return [*approvals, told]
    return [
        told.model_copy(update={"run_id": approval.run_id})
        if approval is allowed[-1]
        else approval
        for approval in approvals
    ]


async def _list(
    session: AsyncSession,
    thread_id: UUID,
    first: ColumnElement[datetime],
    end: ColumnElement[datetime],
    expires_after: timedelta,
    but: str | None = None,
) -> list[Approval]:
    """The approvals of the thread's runs from first until end, oldest first, as those
    runs and the one at end, all leaving out the run but, settled them"""
    events = (
        select(func.jsonb_agg(aggregate_order_by(RunEvent.event, RunEvent.id)))
        .where(
            RunEvent.run_id == Run.id,
            Run.created_at < end,
            or_(
                RunEvent.type == EventType.RUN_FINISHED,
                and_(
                    RunEvent.type == EventType.CUSTOM,
                    RunEvent.event["name"].astext == ACTION_RAN,
                ),
            ),
        )
        .correlate(Run)
        .scalar_subquery()
    )
    runs = await session.execute(
        select(
            Run.id,
            Run.created_at,
            Run.finished_at,
            Run.input["resume"].label("resume"),
            events.label("events"),
        )
        .where(
            Run.thread_id == thread_id,
            COUNTS_AS_LATEST,
            Run.id.is_distinct_from(but),
            Run.created_at >= first,
            Run.created_at <= end,
        )
        .order_by(Run.created_at, Run.id)
    )
    approvals: list[Approval] = []
    for run in runs:
        answers = [ResumeEntry.model_validate(entry) for entry in run.resume or []]
        approvals = [
            _settled(approval, run.created_at, answers) for approval in approvals
        ]
        for event in run.events or []:
            for told in _told(run, event, expires_after):
                approvals = _added(approvals, told)
    now = datetime.now(UTC)
    return [
        approval.model_copy(update={"status": ApprovalStatus.expired})
        if approval.status == ApprovalStatus.waiting and approval.expires_at <= now
        else approval
        for approval in approvals
    ]


async def list_approvals(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    before: datetime | None,
    limit: int,
    expires_after: timedelta,
) -> list[Approval]:
    """The approvals that belong to a page of the thread's messages, the latest limit
    written before before when given, oldest first"""
    starts = select(func.min(Run.created_at)).where(Run.thread_id == thread_id, _STARTS)
    async with sessions() as session:
        return await _list(
            session,
            thread_id,
            starts.where(
                Run.created_at >= page_start(thread_id, before, limit)
            ).scalar_subquery(),
            _NEVER
            if before is None
            else func.coalesce(
                starts.where(Run.created_at >= before).scalar_subquery(), _NEVER
            ),
            expires_after,
        )


async def list_latest_approvals(
    session: AsyncSession,
    thread_id: UUID,
    expires_after: timedelta,
    but: str | None = None,
) -> list[Approval]:
    """The approvals since the thread's latest run that wasn't an answer, leaving out
    the run but; only these can wait for the user"""
    return await _list(
        session,
        thread_id,
        select(func.max(Run.created_at))
        .where(Run.thread_id == thread_id, _STARTS, Run.id.is_distinct_from(but))
        .scalar_subquery(),
        _NEVER,
        expires_after,
        but,
    )


async def list_waiting_approvals(
    session: AsyncSession,
    thread_id: UUID,
    expires_after: timedelta,
    but: str | None = None,
) -> dict[str, Approval]:
    """The thread's approvals that wait for the user, by id, leaving out the run but"""
    return {
        approval.id: approval
        for approval in await list_latest_approvals(
            session, thread_id, expires_after, but
        )
        if approval.status == ApprovalStatus.waiting
    }


async def get_approval(
    sessions: async_sessionmaker[AsyncSession],
    thread_id: UUID,
    approval_id: str,
    expires_after: timedelta,
) -> Approval | None:
    """The thread's approval approval_id as its latest run that wasn't an answer left
    it, none when it isn't from just before that run"""
    async with sessions() as session:
        approvals = await _list(
            session,
            thread_id,
            select(Run.created_at)
            .where(Run.thread_id == thread_id, _STARTS)
            .order_by(Run.created_at.desc())
            .offset(1)
            .limit(1)
            .scalar_subquery(),
            _NEVER,
            expires_after,
        )
    return next((found for found in approvals if found.id == approval_id), None)
