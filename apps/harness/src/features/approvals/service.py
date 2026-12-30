from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_runtime import ThreadNotFound, ThreadStatus
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.checkpoint.serde.types import ERROR, INTERRUPT, RESUME
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.runners.runner import Runner
from src.features.approvals.enums import ApprovalStatus
from src.features.approvals.schemas import Approval
from src.features.approvals.shown import load_shown
from src.features.runs.repository import list_page_runs


def _asked(
    checkpoint: CheckpointTuple,
    answers: Mapping[str, dict[str, JsonValue]],
    waits_until: datetime | None,
) -> list[Approval]:
    """The approvals the checkpoint's tasks asked about, settled by the user's answers;
    one with no answer whose task hasn't run waits until waits_until, when given"""
    tasks: dict[str, dict[str, Any]] = {}
    for task_id, channel, value in checkpoint.pending_writes or []:
        tasks.setdefault(task_id, {})[channel] = value
    approvals: list[Approval] = []
    for writes in tasks.values():
        ran = any(channel not in (INTERRUPT, RESUME, ERROR) for channel in writes)
        for interrupt in writes.get(INTERRUPT, ()):
            action = interrupt.value
            answer = answers.get(interrupt.id)
            responses = (answer or {}).get("responses", {})
            if answer is not None:
                status = (
                    ApprovalStatus.denied
                    if answer.get("type") == "reject"
                    or any(r["action"] != "accept" for r in responses.values())
                    else ApprovalStatus.allowed
                )
            elif waits_until is not None and not ran:
                status = ApprovalStatus.waiting
            else:
                status = ApprovalStatus.expired
            details = (
                {
                    "tool_call_id": action["tool_call_id"],
                    "tool": action["name"],
                    "args": answer["edited_action"]["args"]
                    if answer is not None and answer["type"] == "edit"
                    else action["args"],
                    **load_shown(action["description"])._asdict(),
                }
                if action["type"] == "tool_approval"
                else {
                    "tool_call_id": None,
                    "tool": action["tool_name"],
                    "args": {
                        key: response.get("content")
                        for key, response in responses.items()
                    },
                    "target": None,
                    "reason": None,
                    "requests": {
                        request["key"]: {
                            key: value for key, value in request.items() if key != "key"
                        }
                        for request in action["requests"]
                    },
                }
            )
            approvals.append(
                Approval(
                    id=interrupt.id,
                    run_id=UUID(str(checkpoint.metadata["run_id"])),
                    **details,
                    question=action.get("question"),
                    status=status,
                    expires_at=waits_until
                    if status == ApprovalStatus.waiting
                    else None,
                )
            )
    return approvals


def _ran(checkpoint: CheckpointTuple) -> list[Approval]:
    """The actions that ran without asking by the checkpoint and its tasks"""
    return [
        Approval(
            id=f"{checkpoint.metadata['run_id']}/{action['tool_call_id']}",
            run_id=UUID(str(checkpoint.metadata["run_id"])),
            tool_call_id=action["tool_call_id"],
            tool=action["name"],
            args=action["args"],
            **load_shown(action["description"])._asdict(),
            status=action["status"],
        )
        for action in [
            *checkpoint.checkpoint["channel_values"].get("actions_ran", []),
            *(
                action
                for _, channel, value in checkpoint.pending_writes or []
                if channel == "actions_ran"
                for action in value
            ),
        ]
    ]


class ApprovalService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        checkpointer: Callable[[], BaseCheckpointSaver],
        expires_after: timedelta,
    ) -> None:
        """Reads approvals from the threads' checkpoints, the runs on the harness's
        tables and the runtime, and how long an approval waits for the user"""
        self._sessions = sessions
        self._runner = runner
        self._checkpointer = checkpointer
        self._expires_after = expires_after

    async def _latest(
        self, thread_id: UUID
    ) -> tuple[CheckpointTuple | None, datetime | None]:
        """The thread's latest checkpoint, and until when its approvals wait for the
        user, none once that passed or when the thread isn't paused"""
        latest = await self._checkpointer().aget_tuple(
            {"configurable": {"thread_id": str(thread_id), "checkpoint_ns": ""}}
        )
        try:
            thread = await self._runner.runtime.threads.get(thread_id)
        except ThreadNotFound:
            return latest, None
        if (
            latest is None
            or thread.status != ThreadStatus.interrupted
            or thread.interrupted_by is None
        ):
            return latest, None
        paused = await self._runner.runtime.runs.get(thread.interrupted_by)
        if paused.ended_at is None:
            return latest, None
        until = paused.ended_at + self._expires_after
        return latest, until if until > datetime.now(UTC) else None

    async def list(
        self, thread_id: UUID, before: datetime | None, limit: int
    ) -> list[Approval]:
        """The approvals of a page of the thread's latest limit messages before before,
        oldest first: each run's actions that ran unasked, then those it asked about"""
        latest, waits_until = await self._latest(thread_id)
        run_ids = await list_page_runs(self._sessions, thread_id, before, limit)
        if not run_ids:
            return []
        answers = await self._runner.list_answers(thread_id, run_ids[0])
        found: list[tuple[list[Approval], list[Approval]]] = []
        for run_id in run_ids:
            async for checkpoint in self._checkpointer().alist(
                {"configurable": {"thread_id": str(thread_id), "checkpoint_ns": ""}},
                filter={"run_id": str(run_id)},
                limit=1,
            ):
                found.append(
                    (
                        _ran(checkpoint),
                        _asked(
                            checkpoint,
                            answers,
                            waits_until
                            if latest is not None
                            and checkpoint.checkpoint["id"] == latest.checkpoint["id"]
                            else None,
                        ),
                    )
                )
        shown_calls = {
            approval.tool_call_id for _, asked in found for approval in asked
        }
        approvals: list[Approval] = []
        for ran, asked in found:
            for approval in ran:
                if approval.tool_call_id not in shown_calls:
                    shown_calls.add(approval.tool_call_id)
                    approvals.append(approval)
            approvals.extend(asked)
        return approvals

    async def waiting(self, thread_id: UUID) -> dict[str, Approval]:
        """The thread's approvals that wait for the user, by id"""
        latest, waits_until = await self._latest(thread_id)
        if latest is None or waits_until is None:
            return {}
        answers = await self._runner.list_answers(
            thread_id, UUID(str(latest.metadata["run_id"]))
        )
        return {
            approval.id: approval
            for approval in _asked(latest, answers, waits_until)
            if approval.status == ApprovalStatus.waiting
        }
