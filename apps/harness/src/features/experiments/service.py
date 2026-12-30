import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractContextManager, asynccontextmanager
from datetime import datetime
from functools import partial
from pathlib import Path as FilePath
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

import anyio
from agent_runtime import RunStatus
from langgraph.store.base import BaseStore
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.agents.sothoth.middlewares.spend_limit_middleware import daily_limit_answer
from src.app.preferences import get_preferences
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth, WikiAccessUnavailable, ZumiApi
from src.core.config import (
    ExperimentSettings,
    MathsSettings,
    SandboxSettings,
    SpendSettings,
    WikiSettings,
)
from src.core.exceptions import Conflict, NotFound, ServiceUnavailable
from src.core.runners.runner import Runner
from src.features.experiments.domain import (
    failure_code,
    is_note,
    run_views,
    shown_experiments,
)
from src.features.experiments.repository import (
    create_experiment,
    get_latest_experiment,
    list_experiment_runs,
    list_thread_experiments,
)
from src.features.experiments.schemas import (
    ExperimentRead,
    ExperimentRunRead,
    ExperimentView,
    ShownExperiment,
)
from src.features.runs.usage import save_sandbox
from src.infrastructure.experiments import (
    EXPERIMENTS,
    ExperimentBlockEdited,
    ExperimentSlots,
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    execute_experiment,
    experiment_card,
    found_note_block,
    note_block,
    read_code,
    shown_run,
    with_note_block,
    write_code,
)
from src.infrastructure.wiki import (
    Access,
    Checkout,
    EditsClashed,
    PagesFailedChecks,
    WikiFailed,
    last_author,
    open_checkout,
    page_before,
    page_checks,
    save_checkout,
    user_lines,
)
from src.shared.author.enums import Author


def _notes_with(wiki: FilePath, name: str) -> list[str]:
    """The notes in the wiki that hold the result of the experiment called name"""
    return [
        path.as_posix()
        for page in sorted(wiki.rglob("*.md"))
        if is_note(path := PurePosixPath(page.relative_to(wiki)))
        and page.is_file()
        and found_note_block(page.read_text(encoding="utf-8", errors="replace"), name)
    ]


class ExperimentService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        zumi_api: ZumiApi | None,
        wiki: WikiSettings,
        sandbox: SandboxSettings,
        e2b_api_key: SecretStr | None,
        settings: ExperimentSettings,
        spend: SpendSettings,
        slots: ExperimentSlots,
        maths: MathsSettings,
    ) -> None:
        """Holds the sessions, the Zumi API that gives the wiki tokens, the wiki, the
        sandbox and E2B's key, the experiments' limits, what a sandbox costs, the
        experiments this process runs and how a note's maths is checked"""
        self._sessions = sessions
        self._zumi_api = zumi_api
        self._wiki = wiki
        self._sandbox = sandbox
        self._e2b_api_key = e2b_api_key
        self._settings = settings
        self._spend = spend
        self._slots = slots
        self._maths = maths

    @property
    def retry_after_s(self) -> int:
        """Seconds a run refused for want of a slot waits before it is tried again"""
        return self._settings.retry_after_s

    @asynccontextmanager
    async def _users_wiki(
        self, user_id: UUID, token: str, run_id: UUID
    ) -> AsyncIterator[tuple[Checkout, Access]]:
        """A checkout of the user's wiki, reached as run_id, which is registered for
        the request and ended after it, even when the request is cancelled; raises
        WikiFailed when the wiki can't be reached"""
        if self._zumi_api is None:
            raise WikiFailed("The harness reaches no wiki without the Zumi API")
        registered = await self._zumi_api.register_run(run_id, token)
        try:
            access = RunTokenAuth(
                self._zumi_api, run_id, user_id, registered
            ).wiki_access
            async with open_checkout(self._wiki, access) as checkout:
                yield checkout, access
        except WikiAccessUnavailable as error:
            raise WikiFailed(str(error)) from error
        finally:
            with anyio.CancelScope(shield=True):
                await self._zumi_api.end_run(run_id)

    async def _edited(self, checkout: Checkout, latest: ExperimentRunRead) -> bool:
        """Whether the user changed the experiment's code in the checkout since its
        latest run"""
        experiment = latest.experiment
        if await last_author(
            self._wiki, checkout, f"{EXPERIMENTS}/{experiment.name}"
        ) in (None, self._wiki.author_email):
            return False
        try:
            files = read_code(checkout.path, experiment.name)
        except ExperimentUnrunnable:
            return True
        return code_sha256(experiment.script_path, files) != experiment.code_sha256

    async def _view(
        self, checkout: Checkout, runs: list[ExperimentRunRead]
    ) -> ExperimentView:
        """The experiment as its runs, newest first, and the checkout show it"""
        latest = runs[0]
        folder = checkout.path / EXPERIMENTS / latest.experiment.name
        files = [
            path.relative_to(folder).as_posix()
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        ]
        return ExperimentView(
            runs=run_views(runs),
            script_path=latest.experiment.script_path,
            output=latest.output,
            edited=await self._edited(checkout, latest),
            edited_files=[
                path
                for path in files
                if await last_author(
                    self._wiki,
                    checkout,
                    f"{EXPERIMENTS}/{latest.experiment.name}/{path}",
                )
                not in (None, self._wiki.author_email)
            ],
        )

    async def _save_notes(
        self,
        checkout: Checkout,
        access: Access,
        name: str,
        blocks: Mapping[str, str | None],
        message: str,
    ) -> None:
        """Gives each note of the checkout its block of the experiment called name and
        pushes that, giving the notes another edit changed on the same lines their block
        again, then raises ExperimentBlockEdited for one the user wrote in, left as is"""
        for _ in range(self._wiki.max_push_attempts):
            edited = []
            for path, block in blocks.items():
                page = checkout.path / path
                text = page.read_text(encoding="utf-8")
                if found := found_note_block(text, name):
                    first = text.count("\n", 0, found.start("block")) + 1
                    last = first + found["block"].rstrip("\n").count("\n")
                    if any(
                        first <= number <= last
                        for number, _ in await user_lines(
                            self._wiki, checkout.path, path
                        )
                    ):
                        edited.append(path)
                        continue
                page.write_text(
                    with_note_block(
                        page.read_text(encoding="utf-8", newline=""), name, block
                    ),
                    encoding="utf-8",
                    newline="",
                )
            if len(edited) < len(blocks):
                try:
                    await save_checkout(
                        checkout,
                        self._wiki,
                        access,
                        page_checks(self._maths),
                        message,
                        asked_for=True,
                    )
                except EditsClashed:
                    continue
            if edited:
                raise ExperimentBlockEdited(edited[0])
            return
        raise WikiFailed("Other edits to the wiki kept landing first")

    async def runs(self, user_id: UUID, name: str) -> list[ExperimentRunRead]:
        """Every run of the user's experiment called name, newest first; NotFound when
        it has none"""
        runs = await list_experiment_runs(self._sessions, user_id, name)
        if not runs:
            raise NotFound(f"No experiment {name}")
        return runs

    async def latest(self, user_id: UUID, name: str) -> ExperimentRead:
        """The newest row of the user's experiment called name; NotFound when they have
        none"""
        latest = await get_latest_experiment(self._sessions, user_id, name)
        if latest is None:
            raise NotFound(f"No experiment {name}")
        return latest

    def e2b_api_key(self) -> SecretStr:
        """E2B's API key; ServiceUnavailable when the harness has none"""
        if self._e2b_api_key is None:
            raise ServiceUnavailable("The harness has no sandbox")
        return self._e2b_api_key

    async def daily_limit_refusal(self, store: BaseStore, user_id: UUID) -> str | None:
        """Why the user may not run an experiment once they reached their daily limit,
        with their preferences in store, none before that"""
        preferences = await get_preferences(store, user_id)
        return await daily_limit_answer(
            self._sessions, user_id, preferences.limited(self._spend)
        )

    def slot(self, user_id: UUID) -> AbstractContextManager[None]:
        """Holds a slot for the user's run; raises ExperimentUnrunnable when the process
        or the user runs as many experiments as they may"""
        return self._slots.held(user_id, None)

    async def thread_experiments(
        self,
        user_id: UUID,
        thread_id: UUID,
        before: datetime | None,
        limit: int,
        runner: Runner,
    ) -> list[ShownExperiment]:
        """The experiments the user's runs did, oldest first, of the page of the
        thread's messages before and limit name, with those of a run that is still
        going"""
        found = await list_thread_experiments(
            self._sessions, user_id, thread_id, before, limit
        )
        run_ids = [
            shown.experiment.run_id for shown in found if shown.experiment.run_id
        ]
        running = (
            {
                run.run_id
                for run in (
                    await runner.runtime.runs.list(
                        run_ids=run_ids, statuses=[RunStatus.running]
                    )
                ).runs
            }
            if run_ids
            else set()
        )
        return shown_experiments(found, running)

    async def view(self, user_id: UUID, token: str, name: str) -> ExperimentView:
        """The user's experiment: its runs and which of its code they edited;
        ServiceUnavailable when their wiki can't be reached"""
        runs = await self.runs(user_id, name)
        try:
            async with self._users_wiki(user_id, token, uuid7()) as (checkout, _):
                return await self._view(checkout, runs)
        except WikiFailed as error:
            raise ServiceUnavailable(str(error)) from error

    async def run(
        self,
        user_id: UUID,
        token: str,
        name: str,
        latest: ExperimentRead,
        key: SecretStr,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Runs the code of the user's experiment in their wiki in the sandbox, declared
        again as theirs when they changed it, and updates each note it is in, yielding
        started, output as the code prints it, then finished with its card or failed
        with why"""
        run_id = uuid7()
        yield "started", {"name": name}
        try:
            async with self._users_wiki(user_id, token, run_id) as (checkout, access):
                files = read_code(checkout.path, name)
                experiment = latest
                if code_sha256(latest.script_path, files) != latest.code_sha256:
                    checked_code(
                        latest.script_path, files, self._settings.max_code_bytes
                    )
                    experiment = await create_experiment(
                        self._sessions,
                        **latest.model_dump(
                            exclude={
                                "id",
                                "created_at",
                                "files",
                                "code_sha256",
                                "author",
                                "run_id",
                            }
                        ),
                        files=files,
                        code_sha256=code_sha256(latest.script_path, files),
                        author=Author.user,
                        run_id=None,
                    )
                output = ""
                arrived = asyncio.Event()

                def printed(chunk: str) -> None:
                    nonlocal output
                    output = (output + chunk)[-self._settings.max_output_chars :]
                    arrived.set()

                async def run_in_sandbox() -> ExperimentRunRead:
                    async with open_sandbox(
                        self._sandbox,
                        self._sandbox.template,
                        key,
                        run_id,
                        partial(
                            save_sandbox,
                            self._sessions,
                            self._spend,
                            user_id,
                            run_id,
                        ),
                    ) as sandbox:
                        return await execute_experiment(
                            self._sessions,
                            sandbox.start,
                            self._settings,
                            experiment,
                            Author.user,
                            printed,
                        )

                running = asyncio.create_task(run_in_sandbox())
                try:
                    while not running.done():
                        waiting = asyncio.create_task(arrived.wait())
                        await asyncio.wait(
                            [running, waiting], return_when=asyncio.FIRST_COMPLETED
                        )
                        waiting.cancel()
                        arrived.clear()
                        sent, output = output, ""
                        if sent:
                            yield "output", {"output": sent}
                finally:
                    running.cancel()
                    with anyio.CancelScope(shield=True):
                        await asyncio.wait([running])
                run = running.result()
                if notes := _notes_with(checkout.path, name):
                    await self._save_notes(
                        checkout,
                        access,
                        name,
                        dict.fromkeys(notes, note_block(run)),
                        f"Update experiment {name}",
                    )
                yield (
                    "finished",
                    experiment_card(run).model_dump(mode="json", by_alias=True),
                )
        except (
            WikiFailed,
            PagesFailedChecks,
            ExperimentUnrunnable,
            ExperimentBlockEdited,
        ) as error:
            yield "failed", {"code": failure_code(error), "message": str(error)}

    async def add_to_note(
        self, user_id: UUID, token: str, name: str, note: str, run_name: str
    ) -> ExperimentView:
        """Files the run of the user's experiment into the note, in place of its earlier
        result there; NotFound when either is missing, Conflict when they changed the
        result there, ServiceUnavailable when their wiki can't be reached"""
        runs = await self.runs(user_id, name)
        run = next((run for run in runs if f"run_{run.id}" == run_name), None)
        if run is None:
            raise NotFound(f"No {run_name} of {name}")
        try:
            async with self._users_wiki(user_id, token, uuid7()) as (
                checkout,
                access,
            ):
                if not (checkout.path / note).is_file():
                    raise NotFound(f"No note {note}")
                if not (checkout.path / EXPERIMENTS / name).exists():
                    write_code(checkout.path, name, run.experiment.files)
                await self._save_notes(
                    checkout,
                    access,
                    name,
                    {note: note_block(run)},
                    f"Add experiment {name} to {note}",
                )
                return await self._view(checkout, runs)
        except ExperimentBlockEdited as error:
            raise Conflict(str(error)) from error
        except (WikiFailed, PagesFailedChecks) as error:
            raise ServiceUnavailable(str(error)) from error

    async def undo_add_to_note(
        self, user_id: UUID, token: str, name: str, run_name: str, note: str
    ) -> ExperimentView:
        """Puts back the result the note showed before the run was first added, or
        takes the run's out, and does nothing when the note doesn't show the run; the
        errors are add_to_note's"""
        runs = await self.runs(user_id, name)
        try:
            async with self._users_wiki(user_id, token, uuid7()) as (
                checkout,
                access,
            ):
                page = checkout.path / note
                block = (
                    found_note_block(page.read_text(encoding="utf-8"), name)
                    if page.is_file()
                    else None
                )
                if block and shown_run(block["block"]) == run_name:
                    before = await page_before(
                        self._wiki, checkout, note, f"> {run_name} · "
                    )
                    earlier = before and found_note_block(before, name)
                    await self._save_notes(
                        checkout,
                        access,
                        name,
                        {note: earlier["block"] if earlier else None},
                        f"Undo adding experiment {name} to {note}",
                    )
                return await self._view(checkout, runs)
        except ExperimentBlockEdited as error:
            raise Conflict(str(error)) from error
        except (WikiFailed, PagesFailedChecks) as error:
            raise ServiceUnavailable(str(error)) from error
