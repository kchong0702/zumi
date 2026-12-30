from collections.abc import Callable
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from ag_ui.core import ResumeEntry, RunAgentInput, UserMessage
from langchain.agents.middleware.human_in_the_loop import (
    Action,
    ApproveDecision,
    EditDecision,
)
from langgraph.store.base import BaseStore
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.agents.zumi.approval_choices import always_allow
from src.agents.zumi.approval_policy import POLICY
from src.agents.zumi.approval_reply import says_yes
from src.app.agui.events import user_text
from src.app.agui.runner import Runner
from src.app.agui.served_agent import ServedAgent
from src.app.preferences import get_preferences
from src.auth.schemas import User
from src.core.exceptions import Conflict, InvalidInput, NotFound
from src.features.approvals.errors import ApprovalNotWaiting
from src.features.approvals.repository import list_waiting_approvals
from src.features.approvals.schemas import ApprovalChoice
from src.features.runs.enums import Delivery
from src.features.runs.errors import (
    InvalidAnswer,
    RunExists,
    RunNotQueued,
    RunRefused,
    ThreadBusy,
)
from src.features.runs.repository import get_answer_text, get_run, update_queued_message
from src.features.runs.schemas import (
    Allow,
    AllowEdited,
    Answers,
    Choose,
    Deny,
    ForwardedProps,
    RunRead,
)
from src.features.threads.enums import ThreadKind
from src.features.threads.schemas import ThreadRead
from src.features.threads.service import ThreadService
from src.shared.background_work.enums import BackgroundWork

_APPROVAL_ANSWER: TypeAdapter[Allow | AllowEdited | Deny | Choose] = TypeAdapter(
    Annotated[Allow | AllowEdited | Deny | Choose, Field(discriminator="type")]
)
"""How a user answers an action that waits for them"""


def _chosen(choice: ApprovalChoice) -> dict[str, str]:
    """The answer the graph takes for the provider's choice the user picked"""
    return {
        "type": "reject" if choice.kind == "deny" else "approve",
        "choice": choice.value,
    }


class RunService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        agents: dict[ThreadKind, ServedAgent],
        threads: ThreadService,
        learner_store: Callable[[], BaseStore],
        approvals_expire_after: timedelta,
    ) -> None:
        """Holds the sessions on the harness's tables, this process's runner, the agent
        serving each kind, the thread service, users' preferences and approvals' expiry"""
        self._sessions = sessions
        self._runner = runner
        self._agents = agents
        self._threads = threads
        self._learner_store = learner_store
        self._approvals_expire_after = approvals_expire_after

    async def _answer_to_save(
        self,
        message: UserMessage | None,
        props: ForwardedProps,
        thread: ThreadRead,
        served: ServedAgent,
    ) -> str | None:
        """The text of the answer forwardedProps.save names, none without it; 422 for a
        save the thread or mode doesn't take, or naming no answer in the thread"""
        if props.save is None:
            return None
        if (
            message is None
            or props.mode == Mode.deep_research
            or thread.kind not in (ThreadKind.general, ThreadKind.note)
        ):
            raise InvalidInput(
                "Only a new message on a general or note thread, outside deep research "
                "mode, saves an answer"
            )
        answer = (
            None
            if served.answer_name is None
            else await get_answer_text(
                self._sessions, thread.id, served.answer_name, props.save
            )
        )
        if answer is None:
            raise InvalidInput(f"No answer {props.save} in this thread to save")
        return answer

    async def _answers(
        self,
        user_id: UUID,
        run_id: UUID,
        run: RunAgentInput,
        message: UserMessage | None,
        props: ForwardedProps,
        thread: ThreadRead,
        served: ServedAgent,
    ) -> Answers:
        """The user's answers to what waits for them: the run's resume, or a yes to the
        action they were shown when the whole message is one; none otherwise"""
        if not served.asks_approval or await get_run(self._sessions, user_id, run_id):
            return Answers(resume=run.resume or [])
        async with self._sessions() as session:
            waiting = await list_waiting_approvals(
                session, thread.id, self._approvals_expire_after
            )
        if message is not None:
            shown = (
                waiting.get(props.approval)
                if props.approval is not None
                and isinstance(message.content, str)
                and says_yes(message.content)
                else None
            )
            if shown is None:
                return Answers(resume=[])
            yes = (
                ApproveDecision(type="approve")
                if shown.question is None
                else next(
                    (
                        _chosen(choice)
                        for choice in shown.question.choices
                        if choice.kind == "once"
                    ),
                    None,
                )
            )
            if yes is None:
                return Answers(resume=[])
            return Answers(
                resume=[
                    ResumeEntry(interrupt_id=shown.id, status="resolved", payload=yes)
                ]
            )
        resume: list[ResumeEntry] = []
        always: set[str] = set()
        for entry in run.resume or []:
            shown = waiting.get(entry.interrupt_id)
            if shown is None:
                raise RunRefused("The action no longer waits for an answer", None)
            try:
                answer = _APPROVAL_ANSWER.validate_python(entry.payload)
            except ValidationError as error:
                raise InvalidAnswer(error.errors()) from error
            if isinstance(answer, Choose) or shown.question is not None:
                picked = next(
                    (
                        choice
                        for choice in (shown.question.choices if shown.question else ())
                        if isinstance(answer, Choose) and choice.value == answer.choice
                    ),
                    None,
                )
                if picked is None:
                    raise InvalidInput(f"{shown.tool} doesn't wait for that answer")
                resume.append(entry.model_copy(update={"payload": _chosen(picked)}))
                continue
            if isinstance(answer, Allow) and answer.always:
                if not POLICY.can_always_allow(shown.tool):
                    raise InvalidInput(f"{shown.tool} asks every time")
                always.add(shown.tool)
            resume.append(
                entry.model_copy(
                    update={
                        "payload": EditDecision(
                            type="edit",
                            edited_action=Action(name=shown.tool, args=answer.args),
                        )
                        if isinstance(answer, AllowEdited)
                        else {"type": answer.type}
                    }
                )
            )
        return Answers(resume=resume, always_allowed=frozenset(always))

    async def _agent(self, user_id: UUID, run: RunRead) -> ServedAgent:
        """The agent that runs on the run's thread"""
        thread = await self._threads.get(user_id, str(run.thread_id))
        return self._agents[thread.kind]

    async def get(self, user_id: UUID, run_id: UUID) -> RunRead:
        """One of the user's runs; 404 when they have none by that id"""
        found = await get_run(self._sessions, user_id, run_id)
        if found is None:
            raise NotFound(f"No run {run_id}")
        return found

    async def start(
        self,
        user: User,
        run: RunAgentInput,
        message: UserMessage | None,
        props: ForwardedProps,
        token: str,
    ) -> UUID:
        """Queues the message or the resume as a run on the user's thread, or finds it;
        422 for a non-UUID id or a misplaced refresh, 409 for a taken id or busy thread"""
        thread = await self._threads.get(user.id, run.thread_id)
        served = self._agents[thread.kind]
        try:
            run_id = UUID(run.run_id)
        except ValueError:
            run_id = None
        if run_id is None or str(run_id) != run.run_id:
            raise InvalidInput("A run id must be a UUID, lowercase with hyphens")
        saving = await self._answer_to_save(message, props, thread, served)
        answered = await self._answers(
            user.id, run_id, run, message, props, thread, served
        )
        found = await get_run(self._sessions, user.id, run_id)
        if found is not None and found.thread_id == thread.id:
            return run_id
        if found is not None:
            raise RunRefused("The run id is taken", None)
        if (
            thread.subject == BackgroundWork.source_refresh
            and thread.kind == ThreadKind.background
        ) != (props.refresh is not None):
            raise InvalidInput(
                "A run on a source refresh thread needs forwardedProps.refresh, and no "
                "other run takes it"
            )
        turn = RunAgentInput(
            thread_id=str(thread.id),
            run_id=run.run_id,
            messages=[]
            if message is None or answered.resume
            else [UserMessage(id=run.run_id, content=message.content)],
            resume=answered.resume or None,
            forwarded_props={
                **props.model_dump(mode="json", exclude_none=True),
                **({} if saving is None else {"mode": Mode.research}),
                "deep_research": thread.kind == ThreadKind.research,
                "subject": thread.subject if thread.kind == ThreadKind.note else None,
                "open_note": props.open_note,
                "answer_to_save": saving,
            },
        )
        try:
            await self._runner.start(
                served,
                thread.id,
                user.id,
                user.client_id,
                turn,
                None if message is None else user_text(message),
                token,
                Delivery.queue
                if props.source == "schedule"
                else (await get_preferences(self._learner_store(), user.id)).follow_up,
            )
        except RunExists as error:
            if error.thread_id == thread.id:
                return run_id
            raise RunRefused("The run id is taken", None) from error
        except ApprovalNotWaiting as error:
            raise RunRefused(
                "The action no longer waits for an answer", None
            ) from error
        except ThreadBusy as error:
            raise RunRefused(
                "Another run is running on this thread", error.running_run_id
            ) from error
        for tool in answered.always_allowed:
            await always_allow(self._learner_store(), user.id, tool)
        return run_id

    async def cancel(self, user_id: UUID, run: RunRead) -> None:
        """Ends the user's run that is queued or waits to start as cancelled, or asks
        the process working on it to cancel it; 409 when it already ended"""
        served = await self._agent(user_id, run)
        if not await self._runner.cancel(served.name, str(run.thread_id), run.id):
            raise Conflict(f"Run {run.id} already ended")

    async def edit_queued(self, run: RunRead, message: UserMessage) -> None:
        """Replaces the message of the user's queued run; 409 once it left the queue"""
        try:
            await update_queued_message(
                self._sessions, run.id, message, user_text(message)
            )
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error

    async def delete_queued(self, user_id: UUID, run: RunRead) -> None:
        """Deletes the message of the user's queued run, which ends as cancelled; 409
        once it left the queue"""
        served = await self._agent(user_id, run)
        try:
            await self._runner.delete_queued(served.name, run.id)
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error

    async def send_now(self, user_id: UUID, run: RunRead) -> None:
        """Cancels the run holding the queued run's thread, which then runs before the
        thread's other queued runs; 409 once it left the queue"""
        served = await self._agent(user_id, run)
        try:
            await self._runner.send_now(served.name, str(run.thread_id), run.id)
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error
