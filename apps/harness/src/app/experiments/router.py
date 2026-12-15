import asyncio
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncEngine

from src.app.auth import bearer, verified_claims
from src.app.types import Claims
from src.clients.sandbox import open_sandbox
from src.clients.zumi_api import RunTokenAuth, WikiAccessUnavailable, ZumiApi
from src.core.config import (
    ExperimentSettings,
    MathsSettings,
    SandboxSettings,
    WikiSettings,
)
from src.infrastructure.experiments import (
    EXPERIMENTS,
    NAME_PATTERN,
    ExperimentCard,
    ExperimentSlots,
    ExperimentUnrunnable,
    checked_code,
    code_sha256,
    experiment_card,
    note_block,
    read_code,
    run_declaration,
    with_note_block,
)
from src.infrastructure.persistence import (
    Declaration,
    ExperimentAuthor,
    ExperimentNote,
    ExperimentRun,
    NewDeclaration,
    create_declaration,
    create_or_update_experiment_note,
    get_experiment_note,
    get_latest_declaration,
    list_experiment_runs,
)
from src.infrastructure.sources import SOURCES
from src.infrastructure.wiki import (
    Access,
    Checkout,
    Conflict,
    PagesFailedChecks,
    WikiFailed,
    last_author,
    open_checkout,
    page_checks,
    save_checkout,
)

router = APIRouter(prefix="/sothoth/experiments")

Name = Annotated[str, Path(pattern=NAME_PATTERN)]
"""An experiment's name in a path"""


@dataclass(frozen=True)
class Experiments:
    engine: AsyncEngine
    """The engine on the harness's tables, which log experiments"""

    zumi_api: ZumiApi | None
    """Where the wiki tokens come from; none without an MCP hub"""

    wiki: WikiSettings
    """Where the users' wikis are cloned and how they are saved"""

    sandbox: SandboxSettings
    """The sandbox experiments run in"""

    e2b_api_key: SecretStr | None
    """E2B's API key; none runs no experiment"""

    settings: ExperimentSettings
    """How long an experiment runs, how much of it is logged and how many run at
    once"""

    slots: ExperimentSlots
    """The experiments this process runs, by who runs them"""

    maths: MathsSettings
    """How the maths of a note an experiment is filed into is checked"""


class ExperimentView(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_attribute_docstrings=True,
        alias_generator=to_camel,
        populate_by_name=True,
    )

    runs: list[ExperimentCard]
    """Every run of the experiment, newest first"""

    note: str | None
    """The note the user added the experiment to, none until they add it"""

    edited: bool
    """Whether the user edited its code since its last run, so the note shows Edited
    by you, run again to update"""


class AddToNote(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    note: str = Field(pattern=r"^[^/.][^\\]*\.md$")
    """The note's path in the wiki, such as subjects/pods.md"""

    run: str = Field(pattern=r"^run_[0-9]+$")
    """The run whose card was added, such as run_12"""


def experiments(request: Request) -> Experiments:
    """How the harness runs and files experiments"""
    return request.app.state.experiments


@asynccontextmanager
async def _users_wiki(
    setup: Experiments, claims: Claims, token: str, run_id: str
) -> AsyncIterator[tuple[Checkout, Access]]:
    """A checkout of the caller's wiki, reached as run_id, which is registered for
    the request and ended after it, even when the request is cancelled; raises
    WikiFailed when the wiki can't be reached"""
    if setup.zumi_api is None:
        raise WikiFailed("The harness reaches no wiki without the Zumi API")
    registered = await setup.zumi_api.register_run(run_id, "sothoth", token)
    try:
        access = RunTokenAuth(
            setup.zumi_api, run_id, claims.user_id, registered
        ).wiki_access
        async with open_checkout(setup.wiki, access) as checkout:
            yield checkout, access
    except WikiAccessUnavailable as error:
        raise WikiFailed(str(error)) from error
    finally:
        with anyio.CancelScope(shield=True):
            await setup.zumi_api.end_run(run_id)


async def _edited(
    wiki: WikiSettings, checkout: Checkout, latest: ExperimentRun
) -> bool:
    """Whether the user changed the experiment's code in the checkout since its
    latest run"""
    declaration = latest.declaration
    if await last_author(wiki, checkout, f"{EXPERIMENTS}/{declaration.name}") in (
        None,
        wiki.author_email,
    ):
        return False
    try:
        files = read_code(checkout.path, declaration.name)
    except ExperimentUnrunnable:
        return True
    return code_sha256(declaration.script, files) != declaration.code_sha256


async def _file(
    setup: Experiments,
    checkout: Checkout,
    access: Access,
    user_id: UUID,
    run: ExperimentRun,
    note: str,
) -> None:
    """Writes the run's result into note in the checkout, takes it out of the note it
    was in before, pushes that as the research agent, doing the same again on a page
    another edit changed meanwhile, and records it"""
    name = run.declaration.name
    block = note_block(run)
    previous = await get_experiment_note(setup.engine, user_id, name)
    if previous is not None and previous.note != note:
        page = checkout.path / previous.note
        if page.is_file():
            page.write_text(
                with_note_block(page.read_text(encoding="utf-8"), name, None),
                encoding="utf-8",
            )
    page = checkout.path / note
    page.write_text(
        with_note_block(page.read_text(encoding="utf-8"), name, block),
        encoding="utf-8",
    )

    async def redo(conflict: Conflict) -> str:
        return with_note_block(
            conflict.current, name, block if conflict.path == note else None
        )

    await save_checkout(
        checkout,
        setup.wiki,
        access,
        redo,
        page_checks(setup.maths),
        f"Add experiment {name} to {note}",
    )
    await create_or_update_experiment_note(
        setup.engine,
        user_id,
        name,
        ExperimentNote(note=note, experiment_run_id=run.id),
    )


async def _runs(setup: Experiments, claims: Claims, name: str) -> list[ExperimentRun]:
    """Every run of the caller's experiment called name, newest first; 404 when it
    has none"""
    runs = await list_experiment_runs(setup.engine, claims.user_id, name)
    if not runs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No experiment {name}")
    return runs


@router.get("/{name}")
async def experiment(
    name: Name,
    claims: Annotated[Claims, Depends(verified_claims)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentView:
    """The caller's experiment: its runs, the note it is in and whether they edited
    its code since its last run; 503 when their wiki can't be reached"""
    runs = await _runs(setup, claims, name)
    note = await get_experiment_note(setup.engine, claims.user_id, name)
    try:
        async with _users_wiki(
            setup, claims, credentials.credentials, str(uuid4())
        ) as (checkout, _):
            edited = await _edited(setup.wiki, checkout, runs[0])
    except WikiFailed as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    return ExperimentView(
        runs=[experiment_card(run) for run in runs],
        note=None if note is None else note.note,
        edited=edited,
    )


async def latest_declaration(
    name: Name,
    claims: Annotated[Claims, Depends(verified_claims)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> Declaration:
    """The caller's latest declaration of the experiment called name; 404 when they
    have none"""
    latest = await get_latest_declaration(setup.engine, claims.user_id, name)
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


async def experiment_slot(
    claims: Annotated[Claims, Depends(verified_claims)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> AsyncIterator[None]:
    """Holds a slot for the caller's run while its response streams; 429 with
    Retry-After when the process or the caller runs as many experiments as they
    may"""
    with ExitStack() as stack:
        try:
            stack.enter_context(setup.slots.held(claims.user_id, None))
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
    latest: Annotated[Declaration, Depends(latest_declaration)],
    key: Annotated[SecretStr, Depends(e2b_api_key)],
    _: Annotated[None, Depends(experiment_slot)],
    claims: Annotated[Claims, Depends(verified_claims)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> AsyncIterator[ServerSentEvent]:
    """Runs the code of the caller's experiment in their wiki in the sandbox, declared
    again as theirs when they changed it, and updates the note it is in, streaming
    started, output as the code prints it, then finished with its card or failed with
    why"""
    run_id = str(uuid4())
    yield ServerSentEvent(event="started", data={"name": name})
    try:
        async with _users_wiki(setup, claims, credentials.credentials, run_id) as (
            checkout,
            access,
        ):
            files = read_code(checkout.path, name)
            declaration = latest
            if code_sha256(latest.script, files) != latest.code_sha256:
                checked_code(latest.script, files, setup.settings.max_code_bytes)
                declaration = await create_declaration(
                    setup.engine,
                    NewDeclaration(
                        **latest.model_dump(
                            exclude={
                                "id",
                                "created_at",
                                "files",
                                "code_sha256",
                                "declared_by",
                                "run_id",
                                "scope_id",
                            }
                        ),
                        files=files,
                        code_sha256=code_sha256(latest.script, files),
                        declared_by=ExperimentAuthor.user,
                        run_id=None,
                        scope_id=None,
                    ),
                )
            output = ""
            arrived = asyncio.Event()

            def printed(chunk: str) -> None:
                nonlocal output
                output = (output + chunk)[-setup.settings.max_output_chars :]
                arrived.set()

            async def run_in_sandbox() -> ExperimentRun:
                async with open_sandbox(
                    setup.sandbox, setup.sandbox.template, key, run_id
                ) as sandbox:
                    return await run_declaration(
                        setup.engine,
                        sandbox.start,
                        setup.settings,
                        declaration,
                        ExperimentAuthor.user,
                        None,
                        None,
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
            note = await get_experiment_note(setup.engine, claims.user_id, name)
            if note is not None and (checkout.path / note.note).is_file():
                await _file(setup, checkout, access, claims.user_id, run, note.note)
            yield ServerSentEvent(
                event="finished",
                data=experiment_card(run).model_dump(mode="json", by_alias=True),
            )
    except (WikiFailed, PagesFailedChecks, ExperimentUnrunnable) as error:
        yield ServerSentEvent(event="failed", data={"message": str(error)})


@router.post("/{name}/note")
async def add_to_note(
    name: Name,
    added: AddToNote,
    claims: Annotated[Claims, Depends(verified_claims)],
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
    setup: Annotated[Experiments, Depends(experiments)],
) -> ExperimentView:
    """Files the run of the caller's experiment into the note, taking it out of the
    note it was in; 404 when either is missing, 422 for a note among experiments or
    sources, 503 when their wiki can't be reached"""
    runs = await _runs(setup, claims, name)
    run = next((run for run in runs if f"run_{run.id}" == added.run), None)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {added.run} of {name}")
    parts = PurePosixPath(added.note).parts
    if parts[0].lower() in (EXPERIMENTS, SOURCES) or any(
        part.startswith(".") for part in parts
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{added.note} isn't a note an experiment can be added to",
        )
    try:
        async with _users_wiki(
            setup, claims, credentials.credentials, str(uuid4())
        ) as (checkout, access):
            if not (checkout.path / added.note).is_file():
                raise HTTPException(status.HTTP_404_NOT_FOUND, f"No note {added.note}")
            await _file(setup, checkout, access, claims.user_id, run, added.note)
            edited = await _edited(setup.wiki, checkout, runs[0])
    except (WikiFailed, PagesFailedChecks) as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error)) from error
    return ExperimentView(
        runs=[experiment_card(run) for run in runs], note=added.note, edited=edited
    )
