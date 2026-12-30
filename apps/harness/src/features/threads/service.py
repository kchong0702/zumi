from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from agent_runtime import RunStatus
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.types import INTERRUPT
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.app.agui.served_agent import ServedAgent
from src.core.exceptions import InvalidInput, NotFound
from src.core.runners.runner import Runner
from src.features.threads.enums import ThreadKind
from src.features.threads.repository import (
    get_or_create_thread,
    get_research_question,
    get_thread,
    list_research_thread_ids,
    list_thread_messages,
    list_threads,
)
from src.features.threads.schemas import (
    DeepResearchProgress,
    DeepResearchStep,
    MessageRead,
    ThreadRead,
)

_SHOWN = {
    RunStatus.interrupted: "awaiting_approval",
    RunStatus.pending: "pending",
    RunStatus.running: "running",
}
"""How a deep research shows each status of its latest run it is shown in"""


class ThreadService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        agents: dict[ThreadKind, ServedAgent],
        checkpointer: Callable[[], BaseCheckpointSaver],
        max_rounds: int,
    ) -> None:
        """Holds the sessions on the harness's tables, the runner, the agent serving
        each thread kind, the threads' checkpoints and how many rounds deep research
        takes"""
        self._sessions = sessions
        self._runner = runner
        self._agents = agents
        self._checkpointer = checkpointer
        self._max_rounds = max_rounds

    async def get(self, user_id: UUID, thread_id: str) -> ThreadRead:
        """One of the user's threads; 404 when they have none by that id"""
        try:
            parsed_id = UUID(thread_id)
        except ValueError as error:
            raise NotFound(f"No thread {thread_id}") from error
        found = await get_thread(self._sessions, user_id, parsed_id)
        if found is None:
            raise NotFound(f"No thread {thread_id}")
        return found

    async def open(
        self, user_id: UUID, kind: ThreadKind, subject: str | None
    ) -> ThreadRead:
        """The user's thread of the kind, on the subject, made on first use; a new one
        every time for research; 422 for a kind no agent runs on"""
        if kind not in self._agents:
            raise InvalidInput(f"No agent runs on a {kind} thread")
        return await get_or_create_thread(self._sessions, user_id, kind, subject)

    async def messages(
        self, thread_id: UUID, before: datetime | None, limit: int
    ) -> list[MessageRead]:
        """The thread's latest messages, oldest first, written before before when given"""
        return await list_thread_messages(self._sessions, thread_id, before, limit)

    async def _progress(self, research: DeepResearchProgress) -> DeepResearchProgress:
        """research with its plan's progress from its thread's latest checkpoint: the
        started plan, or round 0 for the plan that waits for the user"""
        latest = await self._checkpointer().aget_tuple(
            {
                "configurable": {
                    "thread_id": str(research.thread_id),
                    "checkpoint_ns": "",
                }
            }
        )
        if latest is None:
            return research
        state = latest.checkpoint["channel_values"]
        if state.get("research_plan") is not None:
            plan = state["research_plan"]
            marks = state.get("plan_marks", {})
            return research.model_copy(
                update={
                    "steps": [
                        DeepResearchStep(
                            question=question,
                            status=marks[str(number)]["status"]
                            if str(number) in marks
                            else "open",
                        )
                        for number, question in enumerate(plan["sub_questions"], 1)
                    ],
                    "round": state["research_round"],
                    "max_rounds": self._max_rounds,
                    "note": plan["note"],
                }
            )
        proposed = next(
            (
                interrupt
                for _, channel, value in latest.pending_writes or []
                if channel == INTERRUPT
                for interrupt in value
                if interrupt.value.get("name") == "write_research_plan"
            ),
            None,
        )
        if research.status != "awaiting_approval" or proposed is None:
            return research
        return research.model_copy(
            update={
                "steps": [
                    DeepResearchStep(question=question, status="open")
                    for question in proposed.value["args"]["sub_questions"]
                ],
                "round": 0,
                "max_rounds": self._max_rounds,
                "note": proposed.value["args"]["note"],
                "interrupt_id": proposed.id,
            }
        )

    async def deep_research(self, user_id: UUID) -> list[DeepResearchProgress]:
        """The user's deep research whose latest run waits for them, waits to start or
        is running, newest first"""
        thread_ids = await list_research_thread_ids(self._sessions, user_id)
        latest = await self._runner.latest_runs(thread_ids)
        found: list[DeepResearchProgress] = []
        for thread_id in thread_ids:
            run = latest.get(thread_id)
            if run is None or run.status not in _SHOWN:
                continue
            asked = await get_research_question(self._sessions, thread_id, run.id)
            if asked is None:
                continue
            question, asked_at = asked
            found.append(
                await self._progress(
                    DeepResearchProgress(
                        thread_id=thread_id,
                        run_id=run.id,
                        status=_SHOWN[run.status],
                        question=question,
                        elapsed_s=(datetime.now(UTC) - asked_at).total_seconds(),
                        steps=None,
                        round=None,
                        max_rounds=None,
                        note=None,
                        interrupt_id=None,
                    )
                )
            )
        return found

    async def list(
        self,
        user_id: UUID,
        kind: ThreadKind | None,
        subject: str | None,
        limit: int,
        offset: int,
    ) -> list[ThreadRead]:
        """A page of the user's threads, newest first, only of kind and on subject when
        given"""
        return await list_threads(self._sessions, user_id, kind, subject, limit, offset)
