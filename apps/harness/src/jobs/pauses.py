from datetime import UTC, datetime, timedelta
from uuid import UUID

from agent_runtime import AgentRuntime, RunStatus, ThreadChanged, ThreadStatus

from src.features.approvals.service import ApprovalService


async def release_expired_pauses(
    runtime: AgentRuntime, approvals: ApprovalService, expires_after: timedelta
) -> None:
    """Releases each Zumi thread paused by a run older than expires_after whose cards
    no longer wait, so the runs queued behind it start"""
    seen: set[UUID] = set()
    page_token: str | None = None
    while True:
        page = await runtime.runs.list(
            statuses=[RunStatus.interrupted],
            graph_ids=["zumi"],
            created_before=datetime.now(UTC) - expires_after,
            page_token=page_token,
        )
        for run in page.runs:
            if run.thread_id in seen:
                continue
            seen.add(run.thread_id)
            thread = await runtime.threads.get(run.thread_id)
            if (
                thread.status != ThreadStatus.interrupted
                or thread.interrupted_by is None
                or await approvals.waiting(run.thread_id)
            ):
                continue
            try:
                await runtime.threads.release(
                    run.thread_id, interrupted_by=thread.interrupted_by
                )
            except ThreadChanged:
                pass
        page_token = page.next_page_token
        if page_token is None:
            return
