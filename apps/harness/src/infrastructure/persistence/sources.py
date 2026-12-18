from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from uuid import UUID

from langchain_core.utils.uuid import uuid7
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    and_,
    cast,
    delete,
    exists,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from src.infrastructure.persistence.enums import (
    JobKind,
    SourceKind,
    Subject,
    ThreadKind,
)
from src.infrastructure.persistence.tables import (
    outbox,
    quiz_citations,
    research_reads,
    research_snapshots,
    research_source_versions,
    research_sources,
    run_model_usage,
    runs,
    scheduled_jobs,
    threads,
)
from src.infrastructure.persistence.types import (
    CheckedSource,
    NewSnapshot,
    NewSourceRead,
    PageNote,
    Refresh,
    ResearchRefreshRetryState,
    SourceRead,
    SourceVersion,
)

_SOURCE_READ = [
    research_reads.c.run_id,
    research_reads.c.source_id,
    research_reads.c.version,
    research_source_versions.c.snapshot_id,
    research_snapshots.c.hash,
    research_snapshots.c.kind,
    research_sources.c.address,
    research_sources.c.normalized_address,
    research_reads.c.found_by,
    research_snapshots.c.title,
    research_snapshots.c.author,
    research_snapshots.c.licence,
    research_snapshots.c.doi,
    research_snapshots.c.text,
    research_snapshots.c.page_notes,
    research_snapshots.c.ocr_lines,
    research_snapshots.c.file_id,
    research_reads.c.read_at,
]
"""The columns of a SourceRead"""

_READ_VERSION = and_(
    research_source_versions.c.source_id == research_reads.c.source_id,
    research_source_versions.c.version == research_reads.c.version,
)
"""Joins a read to the version it read"""

_NOT_TEXT = (SourceKind.snippet, SourceKind.image)
"""The kinds of snapshot that aren't a source's text"""


def _reads() -> Select:
    """A query for reads with their sources and snapshots"""
    return (
        select(*_SOURCE_READ)
        .join(research_sources, research_sources.c.id == research_reads.c.source_id)
        .join(research_source_versions, _READ_VERSION)
        .join(
            research_snapshots,
            research_snapshots.c.id == research_source_versions.c.snapshot_id,
        )
    )


def _kept() -> ColumnElement[bool]:
    """Whether a read's snapshot is a source's text, not a search result's or an
    image"""
    return research_snapshots.c.text.is_not(None) & (
        research_snapshots.c.kind != SourceKind.snippet
    )


def _newest_text(source_id: UUID) -> Select:
    """A query for the newest text version of source_id, not a search result's or an
    image's"""
    versions = research_source_versions.c
    return (
        select(versions.version, versions.snapshot_id)
        .join(research_snapshots, research_snapshots.c.id == versions.snapshot_id)
        .where(
            versions.source_id == source_id,
            research_snapshots.c.kind.not_in(_NOT_TEXT),
        )
        .order_by(versions.version.desc())
        .limit(1)
    )


def _outdated_users(source_id: UUID) -> Select:
    """A query for the users whose cited reads point to a text version of source_id
    older than its newest, with other text"""
    versions = research_source_versions.c
    newest = _newest_text(source_id).subquery()
    outdated = (
        select(versions.version)
        .join(
            newest,
            and_(
                versions.version < newest.c.version,
                versions.snapshot_id != newest.c.snapshot_id,
            ),
        )
        .join(research_snapshots, research_snapshots.c.id == versions.snapshot_id)
        .where(
            versions.source_id == source_id,
            research_snapshots.c.kind.not_in(_NOT_TEXT),
        )
    )
    return (
        select(threads.c.user_id)
        .join(runs, runs.c.thread_id == threads.c.id)
        .join(research_reads, research_reads.c.run_id == runs.c.id)
        .where(
            research_reads.c.source_id == source_id,
            research_reads.c.cited,
            research_reads.c.version.in_(outdated),
        )
        .distinct()
    )


def _refresh(user_id: UUID, source_id: UUID) -> dict[str, object]:
    """The outbox row of a refreshes message for user_id about source_id"""
    return {
        "subject": Subject.refreshes,
        "message": Refresh(user_id=user_id, source_id=source_id).model_dump(
            mode="json", by_alias=True
        ),
    }


async def _create_refreshes(connection: AsyncConnection, source_id: UUID) -> None:
    """Adds a refreshes message to the outbox for each user whose cited reads point to
    an older text version of source_id with other text than its newest, and a
    retry_research_refresh job per user due the next midnight UTC, resetting an
    existing one"""
    users = list(await connection.scalars(_outdated_users(source_id)))
    if not users:
        return
    await connection.execute(
        insert(outbox), [_refresh(user, source_id) for user in users]
    )
    retries = upsert(scheduled_jobs).values(
        [
            {
                "kind": JobKind.retry_research_refresh,
                "subject": f"{user}:{source_id}",
                "next_run_at": func.date_trunc("day", func.now(), "UTC")
                + timedelta(days=1),
                "every": timedelta(days=1),
                "state": ResearchRefreshRetryState(attempts=0).model_dump(mode="json"),
            }
            for user in users
        ]
    )
    await connection.execute(
        retries.on_conflict_do_update(
            index_elements=[scheduled_jobs.c.kind, scheduled_jobs.c.subject],
            set_={
                "next_run_at": retries.excluded.next_run_at,
                "every": retries.excluded.every,
                "state": retries.excluded.state,
            },
        )
    )


async def _version(
    connection: AsyncConnection, source_id: UUID, snapshot_id: str, kind: SourceKind
) -> int:
    """The version of source_id with snapshot_id: for a snippet or image any such one,
    for text the newest text version if it has it; else a new one past the newest,
    refreshing each user citing older text when it is text"""
    versions = research_source_versions.c
    newest = (
        select(versions.version, versions.snapshot_id)
        .where(versions.source_id == source_id)
        .order_by(versions.version.desc())
        .limit(1)
    )
    while True:
        found = (
            await connection.execute(
                newest.where(versions.snapshot_id == snapshot_id)
                if kind in _NOT_TEXT
                else newest.join(
                    research_snapshots,
                    research_snapshots.c.id == versions.snapshot_id,
                ).where(research_snapshots.c.kind.not_in(_NOT_TEXT))
            )
        ).first()
        if found is not None and found.snapshot_id == snapshot_id:
            return found.version
        added = await connection.scalar(
            upsert(research_source_versions)
            .values(
                source_id=source_id,
                version=select(func.coalesce(func.max(versions.version), 0) + 1)
                .where(versions.source_id == source_id)
                .scalar_subquery(),
                snapshot_id=snapshot_id,
            )
            .on_conflict_do_nothing()
            .returning(versions.version)
        )
        if added is not None:
            if kind not in _NOT_TEXT:
                await _create_refreshes(connection, source_id)
            return added


async def _insert_snapshot(connection: AsyncConnection, snapshot: NewSnapshot) -> bool:
    """Stores snapshot once, keeping its page notes; whether its id holds its text"""
    values = {"id": snapshot.snapshot_id} | {
        name: value.replace("\x00", "") if isinstance(value, str) else value
        for name, value in snapshot.model_dump().items()
        if name in research_snapshots.c
    }
    stored = upsert(research_snapshots).values(values)
    await connection.execute(
        stored.on_conflict_do_update(
            index_elements=[research_snapshots.c.id],
            set_={"page_notes": stored.excluded.page_notes},
            where=research_snapshots.c.hash == stored.excluded.hash,
        )
    )
    return (
        await connection.scalar(
            select(research_snapshots.c.hash).where(
                research_snapshots.c.id == values["id"]
            )
        )
        == values["hash"]
    )


async def create_source_read(
    engine: AsyncEngine, read: NewSourceRead
) -> SourceRead | None:
    """Records that a run read a version of a source, storing its snapshot once; None,
    recording nothing, when another text holds the snapshot's id"""
    normalized_address = read.normalized_address.replace("\x00", "")
    async with engine.begin() as connection:
        if not await _insert_snapshot(connection, read):
            return None
        source_id = await connection.scalar(
            upsert(research_sources)
            .values(
                id=uuid7(),
                normalized_address=normalized_address,
                address=read.address.replace("\x00", ""),
            )
            .on_conflict_do_nothing()
            .returning(research_sources.c.id)
        ) or await connection.scalar(
            select(research_sources.c.id).where(
                research_sources.c.normalized_address == normalized_address
            )
        )
        version = await _version(connection, source_id, read.snapshot_id, read.kind)
        await connection.execute(
            upsert(research_reads)
            .values(
                run_id=read.run_id,
                source_id=source_id,
                version=version,
                found_by=read.found_by,
                read_at=read.read_at,
            )
            .on_conflict_do_nothing()
        )
        found = (
            await connection.execute(
                _reads().where(
                    research_reads.c.run_id == read.run_id,
                    research_reads.c.source_id == source_id,
                    research_reads.c.version == version,
                )
            )
        ).one()
    return SourceRead.model_validate(found._asdict())


async def create_read(engine: AsyncEngine, read: SourceRead) -> None:
    """Records that read's run read read's version of its source"""
    async with engine.begin() as connection:
        await connection.execute(
            upsert(research_reads)
            .values(
                run_id=read.run_id,
                source_id=read.source_id,
                version=read.version,
                found_by=read.found_by,
                read_at=read.read_at,
            )
            .on_conflict_do_nothing()
        )


async def get_run_read(
    engine: AsyncEngine, run_id: str, normalized_address: str
) -> SourceRead | None:
    """The latest snapshot of normalized_address that run_id read"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _reads()
                .where(
                    research_reads.c.run_id == run_id,
                    research_sources.c.normalized_address == normalized_address,
                    _kept(),
                )
                .order_by(research_reads.c.id.desc())
                .limit(1)
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


def _run_user(run_id: str) -> ColumnElement[UUID]:
    """The user whose thread run_id is on"""
    run = runs.alias("run")
    thread = threads.alias("thread")
    return (
        select(thread.c.user_id)
        .join(run, run.c.thread_id == thread.c.id)
        .where(run.c.id == run_id)
        .scalar_subquery()
    )


def _read_by(user: UUID | ColumnElement[UUID]) -> Select:
    """A query for the latest snapshot user read in any run"""
    return (
        _reads()
        .join(runs, runs.c.id == research_reads.c.run_id)
        .join(threads, threads.c.id == runs.c.thread_id)
        .where(
            threads.c.user_id == user,
            research_snapshots.c.kind != SourceKind.snippet,
        )
        .order_by(research_reads.c.read_at.desc(), research_reads.c.id.desc())
        .limit(1)
    )


async def get_snapshot_notes(
    engine: AsyncEngine, snapshot_id: str, hash: str
) -> tuple[PageNote, ...]:
    """The page notes of the snapshot snapshot_id, when its text has hash"""
    async with engine.connect() as connection:
        notes = await connection.scalar(
            select(research_snapshots.c.page_notes).where(
                research_snapshots.c.id == snapshot_id,
                research_snapshots.c.hash == hash,
            )
        )
    return tuple(PageNote.model_validate(note) for note in notes or ())


async def get_user_source(
    engine: AsyncEngine, run_id: str, snapshot_id: str
) -> SourceRead | None:
    """run_id's user's latest read of the source snapshot snapshot_id"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(_run_user(run_id)).where(
                    research_source_versions.c.snapshot_id == snapshot_id, _kept()
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_kept_source(
    engine: AsyncEngine, user_id: UUID, source_id: UUID
) -> SourceRead | None:
    """user_id's latest read of source_id's text"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(user_id).where(
                    research_reads.c.source_id == source_id, _kept()
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_user_image(
    engine: AsyncEngine, run_id: str, image_id: str
) -> SourceRead | None:
    """The latest save of the image image_id by run_id's user"""
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                _read_by(_run_user(run_id)).where(
                    research_source_versions.c.snapshot_id == image_id,
                    research_snapshots.c.kind == SourceKind.image,
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_run_user_id(engine: AsyncEngine, run_id: str) -> UUID | None:
    """The user whose thread run_id is on"""
    async with engine.connect() as connection:
        return (await connection.execute(select(_run_user(run_id)))).scalar()


async def get_newer_version(
    engine: AsyncEngine, read: SourceRead
) -> SourceVersion | None:
    """The newest text version of read's source, when it is later than read's and its
    text differs, which makes read out of date"""
    versions = research_source_versions.c
    async with engine.connect() as connection:
        found = (
            await connection.execute(
                select(versions.version, versions.snapshot_id, versions.fetched_at)
                .join(
                    research_snapshots,
                    research_snapshots.c.id == versions.snapshot_id,
                )
                .where(
                    versions.source_id == read.source_id,
                    research_snapshots.c.kind.not_in(_NOT_TEXT),
                )
                .order_by(versions.version.desc())
                .limit(1)
            )
        ).first()
    if (
        found is None
        or found.version <= read.version
        or found.snapshot_id == read.snapshot_id
    ):
        return None
    return SourceVersion.model_validate(found._asdict())


async def list_older_texts(engine: AsyncEngine, read: SourceRead) -> dict[str, str]:
    """The text of each snapshot of the versions of read's source before read's, other
    than read's snapshot, by its id"""
    versions = research_source_versions.c
    async with engine.connect() as connection:
        found = await connection.execute(
            select(research_snapshots.c.id, research_snapshots.c.text)
            .distinct()
            .join(
                research_source_versions,
                versions.snapshot_id == research_snapshots.c.id,
            )
            .where(
                versions.source_id == read.source_id,
                versions.version < read.version,
                versions.snapshot_id != read.snapshot_id,
                research_snapshots.c.text.is_not(None),
            )
            .order_by(research_snapshots.c.id)
        )
    return {row.id: row.text for row in found}


async def list_run_sources(engine: AsyncEngine, run_id: str) -> list[SourceRead]:
    """The sources run_id read, oldest first, without search results and images"""
    async with engine.connect() as connection:
        found = await connection.execute(
            _reads()
            .where(research_reads.c.run_id == run_id, _kept())
            .order_by(research_reads.c.id)
        )
    return [SourceRead.model_validate(row._asdict()) for row in found]


async def create_research_source_checks(
    connection: AsyncConnection,
    run_id: str,
    first_check: timedelta,
    pinned: Callable[[str], bool],
) -> None:
    """Adds a check_research_source job, due first_check from now, for each source
    with text run_id cited, unless pinned holds for its address or it has one"""
    cited = await connection.execute(
        select(research_sources.c.id, research_sources.c.address)
        .distinct()
        .join(research_reads, research_reads.c.source_id == research_sources.c.id)
        .join(research_source_versions, _READ_VERSION)
        .join(
            research_snapshots,
            research_snapshots.c.id == research_source_versions.c.snapshot_id,
        )
        .where(research_reads.c.run_id == run_id, research_reads.c.cited, _kept())
    )
    checked = [str(source.id) for source in cited if not pinned(source.address)]
    if checked:
        await connection.execute(
            upsert(scheduled_jobs)
            .values(
                [
                    {
                        "kind": JobKind.check_research_source,
                        "subject": source_id,
                        "next_run_at": func.now() + first_check,
                        "every": first_check,
                    }
                    for source_id in checked
                ]
            )
            .on_conflict_do_nothing()
        )


async def get_checked_source(
    connection: AsyncConnection, source_id: UUID
) -> CheckedSource | None:
    """The address of source_id and the snapshot of its newest text version, none once
    it is gone or has no text"""
    newest = (
        _newest_text(source_id)
        .with_only_columns(research_source_versions.c.snapshot_id)
        .scalar_subquery()
    )
    found = (
        await connection.execute(
            select(research_sources.c.address, newest.label("snapshot_id")).where(
                research_sources.c.id == source_id, newest.is_not(None)
            )
        )
    ).first()
    return None if found is None else CheckedSource.model_validate(found._asdict())


async def create_source_version(
    connection: AsyncConnection, source_id: UUID, snapshot: NewSnapshot
) -> int | None:
    """Stores snapshot once and adds it as source_id's next version, refreshing each
    user citing older text, unless it is the newest text version's text; the version,
    None when another text holds the snapshot's id"""
    if not await _insert_snapshot(connection, snapshot):
        return None
    return await _version(connection, source_id, snapshot.snapshot_id, snapshot.kind)


async def create_refresh(
    connection: AsyncConnection, user_id: UUID, source_id: UUID
) -> bool:
    """Adds a refreshes message to the outbox for user_id when user_id's cited reads
    point to an older text version of source_id with other text than its newest;
    whether it did"""
    users = _outdated_users(source_id).subquery()
    if await connection.scalar(select(users).where(users.c.user_id == user_id)) is None:
        return False
    await connection.execute(insert(outbox).values(_refresh(user_id, source_id)))
    return True


async def delete_research_refresh_retry(
    engine: AsyncEngine, run_id: str, source_id: UUID
) -> None:
    """Deletes the retry_research_refresh job of run_id's user for source_id"""
    async with engine.begin() as connection:
        await connection.execute(
            delete(scheduled_jobs).where(
                scheduled_jobs.c.kind == JobKind.retry_research_refresh,
                scheduled_jobs.c.subject
                == cast(_run_user(run_id), Text) + f":{source_id}",
            )
        )


async def uncite_reads(
    engine: AsyncEngine, run_id: str, source_id: UUID, cited: Collection[str]
) -> None:
    """Marks uncited the reads of source_id by run_id's user's runs that ended before
    run_id started whose snapshot isn't one of cited"""
    run = runs.alias("run")
    async with engine.begin() as connection:
        await connection.execute(
            update(research_reads)
            .where(
                research_reads.c.source_id == source_id,
                research_reads.c.cited,
                research_reads.c.run_id.in_(
                    select(runs.c.id)
                    .join(threads, threads.c.id == runs.c.thread_id)
                    .where(
                        threads.c.user_id == _run_user(run_id),
                        runs.c.finished_at
                        < select(run.c.started_at)
                        .where(run.c.id == run_id)
                        .scalar_subquery(),
                    )
                ),
                _READ_VERSION,
                research_source_versions.c.snapshot_id.not_in(cited),
            )
            .values(cited=False)
        )


async def delete_uncited_reads(connection: AsyncConnection, keep: timedelta) -> None:
    """Deletes each uncited read whose run is gone or ended more than keep ago, then
    each source no read and no quiz citation points to, with its versions and its
    check and retry jobs, then each snapshot no version points to"""
    await connection.execute(
        delete(research_reads).where(
            ~research_reads.c.cited,
            or_(
                research_reads.c.run_id.is_(None),
                research_reads.c.run_id.in_(
                    select(runs.c.id).where(runs.c.finished_at < func.now() - keep)
                ),
            ),
        )
    )
    gone = [
        str(source_id)
        for source_id in await connection.scalars(
            delete(research_sources)
            .where(
                ~exists().where(research_reads.c.source_id == research_sources.c.id),
                ~exists().where(quiz_citations.c.source_id == research_sources.c.id),
            )
            .returning(research_sources.c.id)
        )
    ]
    if gone:
        await connection.execute(
            delete(scheduled_jobs).where(
                or_(
                    and_(
                        scheduled_jobs.c.kind == JobKind.check_research_source,
                        scheduled_jobs.c.subject.in_(gone),
                    ),
                    and_(
                        scheduled_jobs.c.kind == JobKind.retry_research_refresh,
                        func.split_part(scheduled_jobs.c.subject, ":", 2).in_(gone),
                    ),
                )
            )
        )
    await connection.execute(
        delete(research_snapshots).where(
            ~exists().where(
                research_source_versions.c.snapshot_id == research_snapshots.c.id
            )
        )
    )


async def count_refresh_tokens(
    engine: AsyncEngine, run_id: str, since: datetime
) -> int:
    """The tokens the runs on run_id's user's source refresh thread wrote and read
    since since"""
    async with engine.connect() as connection:
        return (
            await connection.execute(
                select(
                    func.coalesce(
                        func.sum(
                            run_model_usage.c.input_tokens
                            + run_model_usage.c.output_tokens
                        ),
                        0,
                    )
                )
                .join(runs, runs.c.id == run_model_usage.c.run_id)
                .join(threads, threads.c.id == runs.c.thread_id)
                .where(
                    threads.c.user_id == _run_user(run_id),
                    threads.c.kind == ThreadKind.source_refresh,
                    runs.c.created_at >= since,
                )
            )
        ).scalar_one()
