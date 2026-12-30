from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from ag_ui.core import EventType, ResumeEntry
from pydantic import JsonValue
from sqlalchemy import ColumnElement, Row, and_, func, literal_column, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import Approval
from src.features.approvals.shown import load_shown
from src.features.runs.models import Run, RunEvent
from src.features.runs.selects import COUNTS_AS_LATEST

_STARTS = and_(COUNTS_AS_LATEST, Run.input["resume"][0].is_(None))
"""Whether a run starts anew instead of answering, which settles what still waits"""

_NEVER = literal_column("'infinity'::timestamptz")
"""A time after every run"""


def _told(
    run: Row, event: dict[str, JsonValue], expires_after: timedelta
) -> list[Approval]:
    """The actions the run's RUN_FINISHED event says it asked about"""
    found = [
        (interrupt["id"], interrupt["metadata"]["langgraph"]["raw"])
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
            **load_shown(action["description"])._asdict(),
            question=action.get("question"),
            status=ApprovalStatus.waiting,
            expires_at=run.finished_at + expires_after,
        )
        for approval_id, action in found
    ]


def _settled(approval: Approval, answers: Sequence[ResumeEntry]) -> Approval:
    """The approval once a run with answers was created"""
    if approval.status != ApprovalStatus.waiting:
        return approval
    if not answers:
        return approval.model_copy(update={"status": ApprovalStatus.expired})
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
    call the user allowed"""
    if any(approval.id == told.id for approval in approvals):
        return approvals
    allowed = [
        approval
        for approval in approvals
        if (approval.tool_call_id, approval.args) == (told.tool_call_id, told.args)
        and approval.status == ApprovalStatus.allowed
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
    but: UUID | None = None,
) -> list[Approval]:
    """The approvals of the thread's runs from first until end, oldest first, as those
    runs and the one at end, all leaving out the run but, settled them"""
    events = (
        select(func.jsonb_agg(aggregate_order_by(RunEvent.event, RunEvent.id)))
        .where(
            RunEvent.run_id == Run.id,
            Run.created_at < end,
            RunEvent.type == EventType.RUN_FINISHED,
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
        approvals = [_settled(approval, answers) for approval in approvals]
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


async def list_latest_approvals(
    session: AsyncSession,
    thread_id: UUID,
    expires_after: timedelta,
    but: UUID | None = None,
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
    but: UUID | None = None,
) -> dict[str, Approval]:
    """The thread's approvals that wait for the user, by id, leaving out the run but"""
    return {
        approval.id: approval
        for approval in await list_latest_approvals(
            session, thread_id, expires_after, but
        )
        if approval.status == ApprovalStatus.waiting
    }
