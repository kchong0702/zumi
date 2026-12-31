from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from ag_ui.core import (
    InputContent,
    ResumeEntry,
    RunAgentInput,
    TextInputContent,
    UserMessage,
)
from agent_runtime import (
    MultitaskStrategy,
    RunNotQueued,
    RunOnOtherThread,
    ThreadChanged,
    ThreadNotFound,
    ThreadStatus,
)
from langchain.agents.middleware.human_in_the_loop import Action, EditDecision
from pydantic import Field, JsonValue, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.enums import Mode
from src.agents.zumi.checks.approval_choices import always_allow
from src.agents.zumi.checks.approval_policy import POLICY
from src.agents.zumi.checks.approval_reply import says_yes
from src.agents.zumi.scheduled_job import scheduled_job
from src.app.agui.executable import Executable
from src.app.agui.run_registry import RunRegistry
from src.app.preferences import get_preferences
from src.auth.schemas import User
from src.core.config import SpendSettings
from src.core.exceptions import Conflict, InvalidInput, NotFound
from src.core.runners.runner import Runner
from src.features.approvals.schemas import Approval
from src.features.approvals.service import ApprovalService
from src.features.runs.constants import RESEARCH, SCHEDULE
from src.features.runs.enums import Delivery
from src.features.runs.errors import (
    DailyLimitReached,
    InvalidAnswer,
    ResearchOff,
    RunRefused,
)
from src.features.runs.repository import delete_run_message, update_queued_message
from src.features.runs.schemas import (
    Allow,
    AllowEdited,
    Answers,
    Deny,
    ForwardedProps,
    RunInputWrite,
    RunRead,
    user_text,
)
from src.features.runs.usage import daily_limit_answer
from src.features.threads.enums import ThreadKind
from src.features.threads.schemas import ThreadRead
from src.features.threads.service import ThreadService
from src.shared.background_work.enums import BackgroundWork
from src.shared.time_stamp import time_stamp

_APPROVAL_ANSWER: TypeAdapter[Allow | AllowEdited | Deny] = TypeAdapter(
    Annotated[Allow | AllowEdited | Deny, Field(discriminator="type")]
)
"""How a user answers an action that waits for them"""


def _decision(shown: Approval, answer: Allow | AllowEdited | Deny) -> JsonValue:
    """The answer as the graph takes it for what shown asks; 422 for a yes to a
    provider's question that has no default for one of its answers"""
    if shown.requests is None:
        if isinstance(answer, AllowEdited):
            return EditDecision(
                type="edit", edited_action=Action(name=shown.tool, args=answer.args)
            )
        return {"type": answer.type}
    if isinstance(answer, Deny):
        return {"responses": {key: {"action": "decline"} for key in shown.requests}}
    responses: dict[str, JsonValue] = {}
    for key, request in shown.requests.items():
        if isinstance(answer, AllowEdited):
            responses[key] = {"action": "accept", "content": answer.args.get(key)}
            continue
        schema = request.get("requested_schema") or {}
        properties = schema.get("properties", {})
        if missing := set(schema.get("required", [])) - {
            name for name, field in properties.items() if "default" in field
        }:
            raise InvalidInput(
                f"{shown.tool} needs an answer for {', '.join(sorted(missing))}"
            )
        responses[key] = {
            "action": "accept",
            **(
                {}
                if request["mode"] == "url"
                else {
                    "content": {
                        name: field["default"]
                        for name, field in properties.items()
                        if "default" in field
                    }
                }
            ),
        }
    return {"responses": responses}


def _stamped(
    content: str | list[InputContent], at: datetime, timezone: str | None
) -> str | list[InputContent]:
    """content after when the user sent it, at, where they are"""
    stamp = time_stamp(at, timezone)
    if isinstance(content, str):
        return f"{stamp} {content}"
    return [TextInputContent(text=f"{stamp} "), *content]


class RunService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        runner: Runner,
        registry: RunRegistry | None,
        agents: dict[ThreadKind, Executable],
        threads: ThreadService,
        approvals: ApprovalService,
        spend: SpendSettings,
    ) -> None:
        """Holds the sessions, the runner, the run registry, the agent of each thread
        kind, the thread and approval services, users' preferences and the spend
        settings"""
        self._sessions = sessions
        self._runner = runner
        self._registry = registry
        self._agents = agents
        self._threads = threads
        self._approvals = approvals
        self._spend = spend

    async def _answer_to_save(
        self,
        message: UserMessage | None,
        props: ForwardedProps,
        thread: ThreadRead,
        served: Executable,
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
            else await self._runner.answer_text(
                thread.id,
                props.save.run_id,
                served.answer_name,
                props.save.message_id,
            )
        )
        if answer is None:
            raise InvalidInput(
                f"No answer {props.save.message_id} of run {props.save.run_id} in this "
                "thread to save"
            )
        return answer

    async def _answers(
        self,
        user_id: UUID,
        run_id: UUID,
        run: RunAgentInput,
        message: UserMessage | None,
        props: ForwardedProps,
        thread: ThreadRead,
    ) -> Answers:
        """The user's answers: the run's resume, or a yes to the action they were shown
        when the whole message is one, 409 while a run holds the thread; else none"""
        if await self._runner.get_run(user_id, run_id):
            return Answers(resume=run.resume or [])
        waiting = await self._approvals.waiting(thread.id)
        if message is not None:
            said_yes = (
                props.approval is not None
                and isinstance(message.content, str)
                and says_yes(message.content)
            )
            shown = waiting.get(props.approval) if said_yes else None
            if said_yes and shown is None:
                try:
                    active = (
                        await self._runner.runtime.threads.get(thread.id)
                    ).active_run_id
                except ThreadNotFound:
                    active = None
                if active is not None:
                    raise RunRefused("Another run is running on this thread", active)
            if shown is None:
                return Answers(resume=[])
            try:
                yes = _decision(shown, Allow(type="approve"))
            except InvalidInput:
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
            if isinstance(answer, Allow) and answer.always:
                if (
                    thread.kind != ThreadKind.general
                    or shown.requests is not None
                    or not POLICY.can_always_allow(shown.tool)
                ):
                    raise InvalidInput(f"{shown.tool} asks every time")
                always.add(shown.tool)
            resume.append(
                entry.model_copy(update={"payload": _decision(shown, answer)})
            )
        return Answers(resume=resume, always_allowed=frozenset(always))

    async def get(self, user_id: UUID, run_id: UUID) -> RunRead:
        """One of the user's runs; 404 when they have none by that id"""
        found = await self._runner.get_run(user_id, run_id)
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
        answered = await self._answers(user.id, run_id, run, message, props, thread)
        found = await self._runner.get_run(user.id, run_id)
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
        interrupted_by = None
        if answered.resume:
            try:
                paused = await self._runner.runtime.threads.get(thread.id)
            except ThreadNotFound:
                paused = None
            if paused is None or paused.status != ThreadStatus.interrupted:
                raise RunRefused("The action no longer waits for an answer", None)
            interrupted_by = paused.interrupted_by
        preferences = await get_preferences(self._store(), user.id)
        refusal = await daily_limit_answer(
            self._sessions, user.id, preferences.limited(self._spend)
        )
        if refusal is not None:
            raise DailyLimitReached(refusal)

        mode = props.mode if saving is None else Mode.research
        if RESEARCH in preferences.capabilities_off and (
            thread.kind in (ThreadKind.note, ThreadKind.research)
            or (thread.kind == ThreadKind.general and mode != Mode.normal)
        ):
            raise ResearchOff
        scheduled = props.source == SCHEDULE
        turn = RunAgentInput(
            thread_id=str(thread.id),
            run_id=run.run_id,
            messages=[]
            if message is None or answered.resume
            else [
                UserMessage(
                    id=run.run_id,
                    content=_stamped(
                        scheduled_job(user_text(message.content))
                        if scheduled
                        else message.content,
                        datetime.now(UTC),
                        props.timezone,
                    ),
                )
            ],
            resume=answered.resume or None,
            forwarded_props={
                **props.model_dump(mode="json", exclude_none=True),
                "mode": mode,
                "force_tool": served.forced_tools.get(
                    Mode.deep_research if thread.kind == ThreadKind.research else mode
                ),
                "deep_research": thread.kind == ThreadKind.research,
                "subject": thread.subject if thread.kind == ThreadKind.note else None,
                "open_note": props.open_note,
                "answer_to_save": saving,
            },
        )
        registered = self._registry is not None and await self._registry.register_run(
            run_id, token
        )
        try:
            await self._runner.start_run(
                served.name,
                RunInputWrite(
                    turn=turn,
                    user_id=user.id,
                    client_id=user.client_id,
                    user_content=None if message is None else message.content,
                    registered=registered,
                ),
                multitask_strategy=MultitaskStrategy.steer
                if not scheduled and preferences.follow_up == Delivery.steer
                else MultitaskStrategy.enqueue,
                yields=scheduled,
                interrupted_by=interrupted_by,
            )
        except (RunOnOtherThread, ThreadChanged) as error:
            if registered and self._registry is not None:
                await self._registry.end_run(run_id)
            raise RunRefused(
                "The run id is taken"
                if isinstance(error, RunOnOtherThread)
                else "The action no longer waits for an answer",
                None,
            ) from error
        for tool in answered.always_allowed:
            await always_allow(self._store(), user.id, tool)
        return run_id

    async def cancel(self, run: RunRead) -> None:
        """Cancels the user's run; 409 when it already ended"""
        if (await self._runner.runtime.runs.get(run.id)).ended_at is not None:
            raise Conflict(f"Run {run.id} already ended")
        await self._runner.runtime.runs.cancel(run.id)

    async def _queued_input(self, run: RunRead) -> RunInputWrite:
        """The input the user's queued run was created or last updated with"""
        return RunInputWrite.model_validate_json(
            await self._runner.runtime.runs.get_input(run.id)
        )

    async def edit_queued(self, run: RunRead, message: UserMessage) -> None:
        """Replaces the message of the user's queued run; 409 once it left the queue"""
        queued = await self._queued_input(run)
        try:
            await self._runner.runtime.runs.update(
                run.id,
                input=queued.model_copy(
                    update={
                        "turn": queued.turn.model_copy(
                            update={
                                "messages": [
                                    UserMessage(
                                        id=str(run.id),
                                        content=_stamped(
                                            message.content,
                                            run.created_at,
                                            (queued.turn.forwarded_props or {}).get(
                                                "timezone"
                                            ),
                                        ),
                                    )
                                ]
                            }
                        ),
                        "user_content": message.content,
                    }
                )
                .model_dump_json()
                .encode(),
            )
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error
        await update_queued_message(self._sessions, run.id, message.content)

    async def delete_queued(self, run: RunRead) -> None:
        """Deletes the message of the user's queued run, which ends as cancelled; 409
        once it left the queue"""
        queued = await self._queued_input(run)
        try:
            await self._runner.runtime.runs.update(
                run.id,
                input=queued.model_copy(update={"deleted": True})
                .model_dump_json()
                .encode(),
            )
            await self._runner.runtime.runs.cancel(run.id, queued_only=True)
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error
        await delete_run_message(self._sessions, run.id)

    async def send_now(self, run: RunRead) -> None:
        """Cancels the run holding the queued run's thread, which then runs before the
        thread's other queued runs; 409 for a run that yields or left the queue"""
        if (await self._runner.runtime.runs.get(run.id)).yields:
            raise Conflict(f"Run {run.id} waits for the thread's other runs")
        try:
            await self._runner.runtime.runs.send_now(run.id)
        except RunNotQueued as error:
            raise Conflict(f"Run {run.id} is no longer queued") from error
