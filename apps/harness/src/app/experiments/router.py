import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path as FilePath
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID

import anyio
from agent_runtime import RunStatus
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from uuid_utils.compat import uuid7

from src.agents.sothoth.spend_limit_middleware import daily_limit_answer
from src.app.preferences import get_preferences
from src.auth.dependencies import bearer, current_user
from src.auth.schemas import User
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth, WikiAccessUnavailable, ZumiApi
from src.core.config import (
    ExperimentSettings,
    MathsSettings,
    SandboxSettings,
    SpendSettings,
    WikiSettings,
)
from src.core.runners.runner import Runner
from src.features.experiments.enums import Comparison, Verdict
from src.features.experiments.repository import (
    create_experiment,
    get_latest_experiment,
    list_experiment_runs,
    list_thread_experiments,
)
from src.features.experiments.schemas import ExperimentRead, ExperimentRunRead
from src.features.runs.router import runner
from src.features.runs.usage import save_sandbox
from src.infrastructure.experiments import (
    EXPERIMENTS,
    NAME_PATTERN,
    ExperimentBlockEdited,
    ExperimentCard,
    ExperimentSlots,
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    execute_experiment,
    experiment_card,
    found_note_block,
    note_block,
    read_code,
    rendered,
    shown_run,
    with_note_block,
    write_code,
)
from src.infrastructure.sources import MEDIA, SOURCES
from src.infrastructure.wiki import (
    Access,
    Checkout,
    Conflict,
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

router = APIRouter(prefix="/experiments")


def _is_note(path: PurePosixPath) -> bool:
    """Whether path, from the wiki's root, is outside the folders that hold no notes"""
    return path.parts[0].lower() not in (EXPERIMENTS, SOURCES, MEDIA) and not any(
        part.startswith(".") for part in path.parts
    )


def _note_path(path: str) -> str:
    """path when an experiment can be added to a note there"""
    if not _is_note(PurePosixPath(path)):
        raise ValueError(f"{path} isn't a note an experiment can be added to")
    return path


Name = Annotated[str, Path(pattern=NAME_PATTERN)]
"""An experiment's name in a path"""

RUN_PATTERN = r"^run_[0-9]+$"
"""An experiment run's id, such as run_12"""

NotePath = Annotated[
    str, Field(pattern=r"^[^/.][^\\]*\.md$"), AfterValidator(_note_path)
]
"""A note's path in the wiki, such as kubernetes/pods.md"""


@dataclass(frozen=True)
class Experiments:
    sessions: async_sessionmaker[AsyncSession]
    """Sessions on the harness's tables, which log experiments"""

    zumi_api: ZumiApi | None
    """Where the wiki tokens come from; none without an MCP server"""

    wiki: WikiSettings
    """Where the users' wikis are cloned and how they are saved"""

    sandbox: SandboxSettings
    """The sandbox experiments run in"""

    e2b_api_key: SecretStr | None
    """E2B's API key; none runs no experiment"""

    settings: ExperimentSettings
    """How long an experiment runs, how much of it is logged and how many run at
    once"""

    spend: SpendSettings
    """What a sandbox costs"""

    slots: ExperimentSlots
    """The experiments this process runs, by who runs them"""

    maths: MathsSettings
    """How the maths of a note an experiment is filed into is checked"""


class ExperimentRunView(ExperimentCard):
    changed_files: list[str]
    """The files whose code differs from the run before's, none for the first run"""


class ExperimentView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    runs: list[ExperimentRunView]
    """Every run of the experiment, newest first"""

    script_path: str
    """The file the latest run ran"""

    output: str
    """The last of what the latest run printed"""

    edited: bool
    """Whether the user edited its code since its last run, so its notes show Edited
    by you, run again to update"""

    edited_files: list[str]
    """The code's files in the wiki that the user changed last"""


class AddToNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    note: NotePath
    """The note to add it to"""

    run: str = Field(pattern=RUN_PATTERN)
    """The run whose card was added, such as run_12"""


class ShownPrediction(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    metric: str
    """The metric that decides the verdict"""

    operator: Comparison
    """How the metric must compare with threshold for the claim to hold"""

    threshold: str
    """The number the metric is compared with"""


class ShownExperiment(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    run_id: UUID
    """The research agent's run that declared it"""

    name: str
    """The experiment's name"""

    claim: str
    """The hypothesis the experiment tests"""

    prediction: ShownPrediction
    """What the result must be for the claim to hold"""

    run: str | None
    """The experiment run's id, such as run_12, none until it ended"""

    verdict: Verdict | None
    """Whether the result met the prediction or the run failed, none until it ended"""

    result: dict[str, str]
    """Each metric the run logged"""

    duration_ms: int | None
    """How long its script ran, none until it ended"""

    code_path: str | None
    """The folder in the user's wiki its code was saved in, none until the research
    agent's run ends, which saves it"""


def experiments(request: Request) -> Experiments:
    """How the harness runs and files experiments"""
    return request.app.state.experiments


@asynccontextmanager
async def _users_wiki(
    setup: Experiments, user: User, token: str, run_id: UUID
) -> AsyncIterator[tuple[Checkout, Access]]:
    """A checkout of the caller's wiki, reached as run_id, which is registered for
    the request and ended after it, even when the request is cancelled; raises
    WikiFailed when the wiki can't be reached"""
    if setup.zumi_api is None:
        raise WikiFailed("The harness reaches no wiki without the Zumi API")
    registered = await setup.zumi_api.register_run(run_id, token)
    try:
        access = RunTokenAuth(setup.zumi_api, run_id, user.id, registered).wiki_access
        async with open_checkout(setup.wiki, access) as checkout:
            yield checkout, access
    except WikiAccessUnavailable as error:
        raise WikiFailed(str(error)) from error
    finally:
        with anyio.CancelScope(shield=True):
            await setup.zumi_api.end_run(run_id)


async def _edited(
    wiki: WikiSettings, checkout: Checkout, latest: ExperimentRunRead
) -> bool:
    """Whether the user changed the experiment's code in the checkout since its
    latest run"""
    experiment = latest.experiment
    if await last_author(wiki, checkout, f"{EXPERIMENTS}/{experiment.name}") in (
        None,
        wiki.author_email,
    ):
        return False
    try:
        files = read_code(checkout.path, experiment.name)
    except ExperimentUnrunnable:
        return True
    return code_sha256(experiment.script_path, files) != experiment.code_sha256


async def _view(
    setup: Experiments, checkout: Checkout, runs: list[ExperimentRunRead]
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
        runs=[
            ExperimentRunView(
                **experiment_card(run).model_dump(),
                changed_files=sorted(
                    path
                    for path in {**before.experiment.files, **run.experiment.files}
                    if before.experiment.files.get(path)
                    != run.experiment.files.get(path)
                ),
            )
            for run, before in zip(runs, [*runs[1:], runs[-1]], strict=True)
        ],
        script_path=latest.experiment.script_path,
        output=latest.output,
        edited=await _edited(setup.wiki, checkout, latest),
        edited_files=[
            path
            for path in files
            if await last_author(
                setup.wiki,
                checkout,
                f"{EXPERIMENTS}/{latest.experiment.name}/{path}",
            )
            not in (None, setup.wiki.author_email)
        ],
    )


def _notes_with(wiki: FilePath, name: str) -> list[str]:
    """The notes in the wiki that hold the result of the experiment called name"""
    return [
        path.as_posix()
        for page in sorted(wiki.rglob("*.md"))
        if _is_note(path := PurePosixPath(page.relative_to(wiki)))
        and page.is_file()
        and found_note_block(page.read_text(encoding="utf-8", errors="replace"), name)
    ]


async def _save_notes(
    setup: Experiments,
    checkout: Checkout,
    access: Access,
    name: str,
    blocks: Mapping[str, str | None],
    message: str,
) -> None:
    """Gives each note of the checkout its block of the experiment called name and
    pushes that, then raises ExperimentBlockEdited for one the user wrote in, left as is"""
    edited = []
    for path, block in blocks.items():
        page = checkout.path / path
        text = page.read_text(encoding="utf-8")
        if found := found_note_block(text, name):
            first = text.count("\n", 0, found.start("block")) + 1
            last = first + found["block"].rstrip("\n").count("\n")
            if any(
                first <= number <= last
                for number, _ in await user_lines(setup.wiki, checkout.path, path)
            ):
                edited.append(path)
                continue
        page.write_text(
            with_note_block(page.read_text(encoding="utf-8", newline=""), name, block),
            encoding="utf-8",
            newline="",
        )

    async def redo(conflict: Conflict) -> str:
        block = found_note_block(conflict.current, name)
        before = found_note_block(conflict.before, name)
        if block and before and block["block"] != before["block"]:
            raise ExperimentBlockEdited(conflict.path)
        return with_note_block(conflict.current, name, blocks[conflict.path])

    if len(edited) < len(blocks):
        await save_checkout(
            checkout,
            setup.wiki,
            access,
            redo,
            page_checks(setup.maths),
            message,
            asked_for=True,
        )
    if edited:
        raise ExperimentBlockEdited(edited[0])


async def _runs(setup: Experiments, user: User, name: str) -> list[ExperimentRunRead]:
    """Every run of the caller's experiment called name, newest first; 404 when it
    has none"""
    runs = await list_experiment_runs(setup.sessions, user.id, name)
    if not runs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No experiment {name}")
    return runs


@router.get("")
async def thread_experiments(
    thread_id: UUID,
    user: Annotated[User, Depends(current_user)],
    setup: Annotated[Experiments, Depends(experiments)],
    runs: Annotated[Runner, Depends(runner)],
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ShownExperiment]:
    """The experiments the caller's runs did, oldest first, of the page of the thread's
    messages before and limit name, with those of a run that is still going"""
    found = await list_thread_experiments(
        setup.sessions, user.id, thread_id, before, limit
    )
    run_ids = [shown.experiment.run_id for shown in found if shown.experiment.run_id]
    running = (
        {
            run.run_id
            for run in (
                await runs.runtime.runs.list(
                    run_ids=run_ids, statuses=[RunStatus.running]
                )
            ).runs
        }
        if run_ids
        else set()
    )
    newest = {shown.experiment.name: shown.experiment.id for shown in found}
    return [
        ShownExperiment(
            run_id=shown.experiment.run_id,
            name=shown.experiment.name,
            claim=shown.experiment.hypothesis,
            prediction=ShownPrediction(
                metric=shown.experiment.metric_name,
                operator=shown.experiment.operator,
                threshold=rendered(shown.experiment.threshold),
            ),
            run=None if card is None else card.run,
            verdict=None if card is None else card.verdict,
            result={} if card is None else card.result,
            duration_ms=None if card is None else card.duration_ms,
            code_path=None
            if shown.experiment.run_id in running
            else f"{EXPERIMENTS}/{shown.experiment.name}",
        )
        for shown in found
        if shown.experiment.run_id is not None
        and (
            shown.run is not None
            or (
                shown.experiment.run_id in running
                and newest[shown.experiment.name] == shown.experiment.id
            )
        )
        for card in [None if shown.run is None else experiment_card(shown.run)]
    ]


@router.get("/{name}")
async def experiment(
    name: Name,
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentView:
    """The caller's experiment: its runs and which of its code they edited; 503 when
    their wiki can't be reached"""
    runs = await _runs(setup, user, name)
    try:
        async with _users_wiki(setup, user, credentials.credentials, uuid7()) as (
            checkout,
            _,
        ):
            return await _view(setup, checkout, runs)
    except WikiFailed as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error


async def latest_experiment(
    name: Name,
    user: Annotated[User, Depends(current_user)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentRead:
    """The newest row of the caller's experiment called name; 404 when they have
    none"""
    latest = await get_latest_experiment(setup.sessions, user.id, name)
    if latest is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No experiment {name}")
    return latest


def e2b_api_key(setup: Annotated[Experiments, Depends(experiments)]) -> SecretStr:
    """E2B's API key; 503 when the harness has none"""
    if setup.e2b_api_key is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The harness has no sandbox"
        )
    return setup.e2b_api_key


async def under_daily_limit(
    request: Request,
    user: Annotated[User, Depends(current_user)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> None:
    """Refuses the caller's run with 402 once they reached their daily limit"""
    preferences = await get_preferences(request.app.state.learner_store, user.id)
    refusal = await daily_limit_answer(
        setup.sessions, user.id, preferences.limited(setup.spend)
    )
    if refusal is not None:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, refusal)


async def experiment_slot(
    user: Annotated[User, Depends(current_user)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> AsyncIterator[None]:
    """Holds a slot for the caller's run while its response streams; 429 with
    Retry-After when the process or the caller runs as many experiments as they
    may"""
    with ExitStack() as stack:
        try:
            stack.enter_context(setup.slots.held(user.id, None))
        except ExperimentUnrunnable as error:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                str(error),
                headers={"Retry-After": str(setup.settings.retry_after_s)},
            ) from error
        yield


@router.post("/{name}/runs", response_class=EventSourceResponse)
async def run_experiment(
    name: Name,
    latest: Annotated[ExperimentRead, Depends(latest_experiment)],
    key: Annotated[SecretStr, Depends(e2b_api_key)],
    _limit: Annotated[None, Depends(under_daily_limit)],
    _slot: Annotated[None, Depends(experiment_slot)],
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> AsyncIterator[ServerSentEvent]:
    """Runs the code of the caller's experiment in their wiki in the sandbox, declared
    again as theirs when they changed it, and updates each note it is in, streaming
    started, output as the code prints it, then finished with its card or failed with
    why"""
    run_id = uuid7()
    yield ServerSentEvent(event="started", data={"name": name})
    try:
        async with _users_wiki(setup, user, credentials.credentials, run_id) as (
            checkout,
            access,
        ):
            files = read_code(checkout.path, name)
            experiment = latest
            if code_sha256(latest.script_path, files) != latest.code_sha256:
                checked_code(latest.script_path, files, setup.settings.max_code_bytes)
                experiment = await create_experiment(
                    setup.sessions,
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
                output = (output + chunk)[-setup.settings.max_output_chars :]
                arrived.set()

            async def run_in_sandbox() -> ExperimentRunRead:
                async with open_sandbox(
                    setup.sandbox,
                    setup.sandbox.template,
                    key,
                    run_id,
                    partial(
                        save_sandbox,
                        setup.sessions,
                        setup.spend,
                        user.id,
                        run_id,
                    ),
                ) as sandbox:
                    return await execute_experiment(
                        setup.sessions,
                        sandbox.start,
                        setup.settings,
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
                        yield ServerSentEvent(event="output", data={"output": sent})
            finally:
                running.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.wait([running])
            run = running.result()
            if notes := _notes_with(checkout.path, name):
                await _save_notes(
                    setup,
                    checkout,
                    access,
                    name,
                    dict.fromkeys(notes, note_block(run)),
                    f"Update experiment {name}",
                )
            yield ServerSentEvent(
                event="finished",
                data=experiment_card(run).model_dump(mode="json", by_alias=True),
            )
    except (
        WikiFailed,
        PagesFailedChecks,
        ExperimentUnrunnable,
        ExperimentBlockEdited,
    ) as error:
        yield ServerSentEvent(
            event="failed",
            data={
                "code": "result_edited"
                if isinstance(error, ExperimentBlockEdited)
                else "not_run"
                if isinstance(error, ExperimentUnrunnable)
                else "wiki_unavailable",
                "message": str(error),
            },
        )


@router.post("/{name}/note")
async def add_to_note(
    name: Name,
    added: AddToNote,
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentView:
    """Files the run of the caller's experiment into the note, in place of its earlier
    result there; 404 when either is missing, 409 when they changed the result there,
    422 for a path that holds no notes, 503 when their wiki can't be reached"""
    runs = await _runs(setup, user, name)
    run = next((run for run in runs if f"run_{run.id}" == added.run), None)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {added.run} of {name}")
    try:
        async with _users_wiki(setup, user, credentials.credentials, uuid7()) as (
            checkout,
            access,
        ):
            if not (checkout.path / added.note).is_file():
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"No note {added.note}")
            if not (checkout.path / EXPERIMENTS / name).exists():
                write_code(checkout.path, name, run.experiment.files)
            await _save_notes(
                setup,
                checkout,
                access,
                name,
                {added.note: note_block(run)},
                f"Add experiment {name} to {added.note}",
            )
            return await _view(setup, checkout, runs)
    except ExperimentBlockEdited as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except (WikiFailed, PagesFailedChecks) as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error


@router.delete("/{name}/note")
async def undo_add_to_note(
    name: Name,
    run: Annotated[str, Query(pattern=RUN_PATTERN)],
    note: Annotated[NotePath, Query()],
    user: Annotated[User, Depends(current_user)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentView:
    """Puts back the result the note showed before run was first added, or takes run's
    out, and does nothing when the note doesn't show run; the errors are add_to_note's"""
    runs = await _runs(setup, user, name)
    try:
        async with _users_wiki(setup, user, credentials.credentials, uuid7()) as (
            checkout,
            access,
        ):
            page = checkout.path / note
            block = (
                found_note_block(page.read_text(encoding="utf-8"), name)
                if page.is_file()
                else None
            )
            if block and shown_run(block["block"]) == run:
                before = await page_before(setup.wiki, checkout, note, f"> {run} · ")
                earlier = before and found_note_block(before, name)
                await _save_notes(
                    setup,
                    checkout,
                    access,
                    name,
                    {note: earlier["block"] if earlier else None},
                    f"Undo adding experiment {name} to {note}",
                )
            return await _view(setup, checkout, runs)
    except ExperimentBlockEdited as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
    except (WikiFailed, PagesFailedChecks) as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
