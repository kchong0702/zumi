from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from uuid import UUID

from ag_ui.core import EventType
from langchain_core.utils.uuid import uuid7
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from src.app.actor import current_actor
from src.features.quizzes.models import QuizCitation
from src.features.runs.models import Run, RunEvent, RunModelUsage
from src.features.sources import models
from src.features.sources.constants import SOURCES_CITED
from src.features.sources.enums import ResearchSourceCheckStatus, SourceKind
from src.features.sources.schemas import (
    PageNote,
    Snapshot,
    SourceRead,
    SourceToCheck,
    SourceVersion,
    UserSource,
)
from src.features.threads.enums import ThreadKind
from src.features.threads.models import Thread
from src.shared.author.enums import Author
from src.shared.background_work.enums import BackgroundWork
from src.shared.outbox.repository import create_outbox_messages
from src.shared.outbox.schemas import CitationRefreshPayload

_SOURCE_READ = [
    models.ResearchRead.run_id,
    models.ResearchRead.source_id,
    models.ResearchRead.version,
    models.ResearchSourceVersion.snapshot_id,
    models.ResearchSnapshot.hash,
    models.ResearchSnapshot.kind,
    models.ResearchSource.address,
    models.ResearchSource.normalized_address,
    models.ResearchRead.found_by,
    models.ResearchSnapshot.title,
    models.ResearchSnapshot.author,
    models.ResearchSnapshot.licence,
    models.ResearchSnapshot.doi,
    models.ResearchSnapshot.text,
    models.ResearchSnapshot.page_notes,
    models.ResearchSnapshot.ocr_lines,
    models.ResearchRead.read_at,
    models.ResearchRead.file_id,
]
"""The columns of a SourceRead"""

_READ_VERSION = and_(
    models.ResearchSourceVersion.source_id == models.ResearchRead.source_id,
    models.ResearchSourceVersion.version == models.ResearchRead.version,
)
"""Joins a read to the version it read"""

_NOT_TEXT = (SourceKind.snippet, SourceKind.image)
"""The kinds of snapshot that aren't a source's text"""

_NEXT_MIDNIGHT = func.date_trunc("day", func.now(), "UTC") + timedelta(days=1)
"""The next midnight UTC"""

_UNREAD = and_(
    ~exists().where(models.ResearchRead.source_id == models.ResearchSource.id),
    ~exists().where(QuizCitation.source_id == models.ResearchSource.id),
)
"""Whether no read and no quiz citation points to a source"""

_UNUSED = ~exists().where(
    models.ResearchSourceVersion.snapshot_id == models.ResearchSnapshot.id
)
"""Whether no version points to a snapshot"""


def _reads() -> Select:
    """A query for reads with their sources and snapshots"""
    return (
        select(*_SOURCE_READ)
        .join(
            models.ResearchSource,
            models.ResearchSource.id == models.ResearchRead.source_id,
        )
        .join(models.ResearchSourceVersion, _READ_VERSION)
        .join(
            models.ResearchSnapshot,
            models.ResearchSnapshot.id == models.ResearchSourceVersion.snapshot_id,
        )
    )


def _kept() -> ColumnElement[bool]:
    """Whether a read's snapshot is a source's text, not a search result's or an
    image"""
    return models.ResearchSnapshot.text.is_not(None) & (
        models.ResearchSnapshot.kind != SourceKind.snippet
    )


def _newest_text(source_id: UUID) -> Select:
    """A query for the newest text version of source_id, not a search result's or an
    image's"""
    versions = models.ResearchSourceVersion
    return (
        select(versions.version, versions.snapshot_id)
        .join(
            models.ResearchSnapshot, models.ResearchSnapshot.id == versions.snapshot_id
        )
        .where(
            versions.source_id == source_id,
            models.ResearchSnapshot.kind.not_in(_NOT_TEXT),
        )
        .order_by(versions.version.desc())
        .limit(1)
    )


def _outdated_users(source_id: UUID) -> Select:
    """A query for the users whose cited reads point to a text version of source_id
    older than its newest, with other text"""
    versions = models.ResearchSourceVersion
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
        .join(
            models.ResearchSnapshot, models.ResearchSnapshot.id == versions.snapshot_id
        )
        .where(
            versions.source_id == source_id,
            models.ResearchSnapshot.kind.not_in(_NOT_TEXT),
        )
    )
    return (
        select(Thread.user_id)
        .join(Run, Run.thread_id == Thread.id)
        .join(models.ResearchRead, models.ResearchRead.run_id == Run.id)
        .where(
            models.ResearchRead.source_id == source_id,
            models.ResearchRead.cited,
            models.ResearchRead.version.in_(outdated),
        )
        .distinct()
    )


async def _create_refreshes(session: AsyncSession, source_id: UUID) -> None:
    """Adds a citations.refresh message to the outbox for each user whose cited reads
    point to an older text version of source_id with other text than its newest, and
    records that user's citation as outdated, tried again from the next midnight UTC"""
    users = list(await session.scalars(_outdated_users(source_id)))
    if not users:
        return
    await create_outbox_messages(
        session,
        [CitationRefreshPayload(user_id=user, source_id=source_id) for user in users],
    )
    outdated = upsert(models.OutdatedCitation).values(
        [
            {"user_id": user, "source_id": source_id, "next_attempt_at": _NEXT_MIDNIGHT}
            for user in users
        ]
    )
    await session.execute(
        outdated.on_conflict_do_update(
            index_elements=[
                models.OutdatedCitation.user_id,
                models.OutdatedCitation.source_id,
            ],
            set_={
                "attempts": 0,
                "next_attempt_at": outdated.excluded.next_attempt_at,
                "updated_at": func.now(),
                "updated_by": current_actor(),
            },
        )
    )


async def _version(
    session: AsyncSession, source_id: UUID, snapshot_id: str, kind: SourceKind
) -> int:
    """The version of source_id with snapshot_id: for a snippet or image any such one,
    for text the newest text version if it has it; else a new one past the newest,
    refreshing each user citing older text when it is text"""
    versions = models.ResearchSourceVersion
    newest = (
        select(versions.version, versions.snapshot_id)
        .where(versions.source_id == source_id)
        .order_by(versions.version.desc())
        .limit(1)
    )
    while True:
        found = (
            await session.execute(
                newest.where(versions.snapshot_id == snapshot_id)
                if kind in _NOT_TEXT
                else newest.join(
                    models.ResearchSnapshot,
                    models.ResearchSnapshot.id == versions.snapshot_id,
                ).where(models.ResearchSnapshot.kind.not_in(_NOT_TEXT))
            )
        ).first()
        if found is not None and found.snapshot_id == snapshot_id:
            return found.version
        added = await session.scalar(
            upsert(models.ResearchSourceVersion)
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
                await _create_refreshes(session, source_id)
            return added


async def _insert_snapshot(session: AsyncSession, snapshot: Snapshot) -> bool:
    """Stores snapshot once, keeping its page notes; whether its id holds its text"""
    values = {"id": snapshot.snapshot_id} | {
        name: value.replace("\x00", "") if isinstance(value, str) else value
        for name, value in snapshot.model_dump().items()
        if name in models.ResearchSnapshot.__table__.c
    }
    stored = upsert(models.ResearchSnapshot).values(values)
    await session.execute(
        stored.on_conflict_do_update(
            index_elements=[models.ResearchSnapshot.id],
            set_={
                "page_notes": stored.excluded.page_notes,
                "updated_at": func.now(),
                "updated_by": current_actor(),
            },
            where=models.ResearchSnapshot.hash == stored.excluded.hash,
        )
    )
    return (
        await session.scalar(
            select(models.ResearchSnapshot.hash).where(
                models.ResearchSnapshot.id == values["id"]
            )
        )
        == values["hash"]
    )


async def create_source_read(
    sessions: async_sessionmaker[AsyncSession],
    snapshot: Snapshot,
    *,
    run_id: str,
    address: str,
    normalized_address: str,
    found_by: Author,
    read_at: datetime,
    file_id: str | None = None,
) -> SourceRead | None:
    """Records that a run read a version of a source, storing its snapshot once; None,
    recording nothing, when another text holds the snapshot's id"""
    normalized_address = normalized_address.replace("\x00", "")
    async with sessions.begin() as session:
        if not await _insert_snapshot(session, snapshot):
            return None
        source_id = await session.scalar(
            upsert(models.ResearchSource)
            .values(
                id=uuid7(),
                normalized_address=normalized_address,
                address=address.replace("\x00", ""),
            )
            .on_conflict_do_nothing()
            .returning(models.ResearchSource.id)
        ) or await session.scalar(
            select(models.ResearchSource.id).where(
                models.ResearchSource.normalized_address == normalized_address
            )
        )
        version = await _version(
            session, source_id, snapshot.snapshot_id, snapshot.kind
        )
        await session.execute(
            upsert(models.ResearchRead)
            .values(
                run_id=run_id,
                source_id=source_id,
                version=version,
                found_by=found_by,
                read_at=read_at,
                file_id=file_id,
            )
            .on_conflict_do_nothing()
        )
        found = (
            await session.execute(
                _reads().where(
                    models.ResearchRead.run_id == run_id,
                    models.ResearchRead.source_id == source_id,
                    models.ResearchRead.version == version,
                )
            )
        ).one()
    return SourceRead.model_validate(found._asdict())


async def create_read(
    sessions: async_sessionmaker[AsyncSession], read: SourceRead
) -> None:
    """Records that read's run read read's version of its source"""
    async with sessions.begin() as session:
        await session.execute(
            upsert(models.ResearchRead)
            .values(
                run_id=read.run_id,
                source_id=read.source_id,
                version=read.version,
                found_by=read.found_by,
                read_at=read.read_at,
                file_id=read.file_id,
            )
            .on_conflict_do_nothing()
        )


async def get_run_read(
    sessions: async_sessionmaker[AsyncSession], run_id: str, normalized_address: str
) -> SourceRead | None:
    """The latest snapshot of normalized_address that run_id read"""
    async with sessions() as session:
        found = (
            await session.execute(
                _reads()
                .where(
                    models.ResearchRead.run_id == run_id,
                    models.ResearchSource.normalized_address == normalized_address,
                    _kept(),
                )
                .order_by(models.ResearchRead.id.desc())
                .limit(1)
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


def _run_user(run_id: str) -> ColumnElement[UUID]:
    """The user whose thread run_id is on"""
    run = aliased(Run)
    thread = aliased(Thread)
    return (
        select(thread.user_id)
        .join(run, run.thread_id == thread.id)
        .where(run.id == run_id)
        .scalar_subquery()
    )


def _read_by(user: UUID | ColumnElement[UUID]) -> Select:
    """A query for the latest snapshot user read in any run"""
    return (
        _reads()
        .join(Run, Run.id == models.ResearchRead.run_id)
        .join(Thread, Thread.id == Run.thread_id)
        .where(
            Thread.user_id == user,
            models.ResearchSnapshot.kind != SourceKind.snippet,
        )
        .order_by(models.ResearchRead.read_at.desc(), models.ResearchRead.id.desc())
        .limit(1)
    )


async def get_snapshot_notes(
    sessions: async_sessionmaker[AsyncSession], snapshot_id: str, hash: str
) -> tuple[PageNote, ...]:
    """The page notes of the snapshot snapshot_id, when its text has hash"""
    async with sessions() as session:
        notes = await session.scalar(
            select(models.ResearchSnapshot.page_notes).where(
                models.ResearchSnapshot.id == snapshot_id,
                models.ResearchSnapshot.hash == hash,
            )
        )
    return tuple(PageNote.model_validate(note) for note in notes or ())


async def get_user_source(
    sessions: async_sessionmaker[AsyncSession], run_id: str, snapshot_id: str
) -> SourceRead | None:
    """run_id's user's latest read of the source snapshot snapshot_id"""
    async with sessions() as session:
        found = (
            await session.execute(
                _read_by(_run_user(run_id)).where(
                    models.ResearchSourceVersion.snapshot_id == snapshot_id, _kept()
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_kept_source(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, source_id: UUID
) -> SourceRead | None:
    """user_id's latest read of source_id's text"""
    async with sessions() as session:
        found = (
            await session.execute(
                _read_by(user_id).where(
                    models.ResearchRead.source_id == source_id, _kept()
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def list_user_sources(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    snapshot_ids: Collection[str],
) -> list[UserSource]:
    """user_id's latest read of each source or image in snapshot_ids, one that kept its
    raw file first, with when it was fetched and last checked"""
    async with sessions() as session:
        found = await session.execute(
            select(
                models.ResearchSnapshot.id,
                models.ResearchSnapshot.kind,
                models.ResearchSnapshot.title,
                models.ResearchSource.address,
                models.ResearchSnapshot.author,
                models.ResearchSnapshot.licence,
                models.ResearchRead.found_by,
                models.ResearchSourceVersion.fetched_at,
                case(
                    (
                        models.ResearchSourceCheck.status
                        != ResearchSourceCheckStatus.unreadable,
                        models.ResearchSourceCheck.last_checked_at,
                    )
                ).label("checked_at"),
                models.ResearchRead.file_id,
            )
            .distinct(models.ResearchSnapshot.id)
            .select_from(models.ResearchRead)
            .join(Run, Run.id == models.ResearchRead.run_id)
            .join(Thread, Thread.id == Run.thread_id)
            .join(
                models.ResearchSource,
                models.ResearchSource.id == models.ResearchRead.source_id,
            )
            .join(models.ResearchSourceVersion, _READ_VERSION)
            .join(
                models.ResearchSnapshot,
                models.ResearchSnapshot.id == models.ResearchSourceVersion.snapshot_id,
            )
            .outerjoin(
                models.ResearchSourceCheck,
                models.ResearchSourceCheck.source_id == models.ResearchSource.id,
            )
            .where(
                Thread.user_id == user_id,
                models.ResearchSnapshot.id.in_(snapshot_ids),
            )
            .order_by(
                models.ResearchSnapshot.id,
                models.ResearchRead.file_id.is_(None),
                models.ResearchRead.read_at.desc(),
                models.ResearchRead.id.desc(),
            )
        )
    return [UserSource.model_validate(row._asdict()) for row in found]


async def get_user_image(
    sessions: async_sessionmaker[AsyncSession], run_id: str, image_id: str
) -> SourceRead | None:
    """The latest save of the image image_id by run_id's user"""
    async with sessions() as session:
        found = (
            await session.execute(
                _read_by(_run_user(run_id)).where(
                    models.ResearchSourceVersion.snapshot_id == image_id,
                    models.ResearchSnapshot.kind == SourceKind.image,
                )
            )
        ).first()
    return None if found is None else SourceRead.model_validate(found._asdict())


async def get_run_user_id(
    sessions: async_sessionmaker[AsyncSession], run_id: str
) -> UUID | None:
    """The user whose thread run_id is on"""
    async with sessions() as session:
        return (await session.execute(select(_run_user(run_id)))).scalar()


async def get_newer_version(
    sessions: async_sessionmaker[AsyncSession], read: SourceRead
) -> SourceVersion | None:
    """The newest text version of read's source, when it is later than read's and its
    text differs, which makes read out of date"""
    versions = models.ResearchSourceVersion
    async with sessions() as session:
        found = (
            await session.execute(
                select(versions.version, versions.snapshot_id, versions.fetched_at)
                .join(
                    models.ResearchSnapshot,
                    models.ResearchSnapshot.id == versions.snapshot_id,
                )
                .where(
                    versions.source_id == read.source_id,
                    models.ResearchSnapshot.kind.not_in(_NOT_TEXT),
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


async def list_older_texts(
    sessions: async_sessionmaker[AsyncSession], read: SourceRead
) -> dict[str, str]:
    """The text of each snapshot of the versions of read's source before read's, other
    than read's snapshot, by its id"""
    versions = models.ResearchSourceVersion
    async with sessions() as session:
        found = await session.execute(
            select(models.ResearchSnapshot.id, models.ResearchSnapshot.text)
            .distinct()
            .join(
                models.ResearchSourceVersion,
                versions.snapshot_id == models.ResearchSnapshot.id,
            )
            .where(
                versions.source_id == read.source_id,
                versions.version < read.version,
                versions.snapshot_id != read.snapshot_id,
                models.ResearchSnapshot.text.is_not(None),
            )
            .order_by(models.ResearchSnapshot.id)
        )
    return {row.id: row.text for row in found}


async def list_run_sources(
    sessions: async_sessionmaker[AsyncSession], run_id: str
) -> list[SourceRead]:
    """The sources run_id read, oldest first, without search results and images"""
    async with sessions() as session:
        found = await session.execute(
            _reads()
            .where(models.ResearchRead.run_id == run_id, _kept())
            .order_by(models.ResearchRead.id)
        )
    return [SourceRead.model_validate(row._asdict()) for row in found]


async def update_cited_reads(session: AsyncSession, run_id: str) -> None:
    """Marks cited run_id's reads of the snapshots its sources_cited events list"""
    await session.execute(
        update(models.ResearchRead)
        .where(
            models.ResearchRead.run_id == run_id,
            _READ_VERSION,
            models.ResearchSourceVersion.snapshot_id.in_(
                select(func.jsonb_array_elements_text(RunEvent.event["value"])).where(
                    RunEvent.run_id == run_id,
                    RunEvent.type == EventType.CUSTOM,
                    RunEvent.event["name"].astext == SOURCES_CITED,
                )
            ),
        )
        .values(cited=True)
    )


async def create_research_source_checks(
    session: AsyncSession,
    run_id: str,
    first_check: timedelta,
    pinned: Callable[[str], bool],
) -> None:
    """Has each source with text run_id cited checked first_check from now, unless
    pinned holds for its address or it is checked already"""
    cited = await session.execute(
        select(models.ResearchSource.id, models.ResearchSource.address)
        .distinct()
        .join(
            models.ResearchRead,
            models.ResearchRead.source_id == models.ResearchSource.id,
        )
        .join(models.ResearchSourceVersion, _READ_VERSION)
        .join(
            models.ResearchSnapshot,
            models.ResearchSnapshot.id == models.ResearchSourceVersion.snapshot_id,
        )
        .where(models.ResearchRead.run_id == run_id, models.ResearchRead.cited, _kept())
    )
    checked = [source.id for source in cited if not pinned(source.address)]
    if checked:
        await session.execute(
            upsert(models.ResearchSourceCheck)
            .values(
                [
                    {
                        "source_id": source_id,
                        "next_check_at": func.now() + first_check,
                        "check_every": first_check,
                    }
                    for source_id in checked
                ]
            )
            .on_conflict_do_nothing()
        )


async def lock_due_source_check(
    session: AsyncSession,
) -> models.ResearchSourceCheck | None:
    """Locks the longest due source check no other process holds for the session's
    transaction, none when no check is due"""
    return await session.scalar(
        select(models.ResearchSourceCheck)
        .where(models.ResearchSourceCheck.next_check_at <= func.now())
        .order_by(models.ResearchSourceCheck.next_check_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


async def update_source_check(
    session: AsyncSession, check: models.ResearchSourceCheck
) -> None:
    """Records that check's source was checked now, checked again check_every from
    now"""
    check.last_checked_at = func.now()
    check.next_check_at = func.now() + check.check_every
    await session.flush()


async def delete_source_check(session: AsyncSession, source_id: UUID) -> None:
    """Stops checking source_id"""
    await session.execute(
        delete(models.ResearchSourceCheck).where(
            models.ResearchSourceCheck.source_id == source_id
        )
    )


async def get_source_to_check(
    session: AsyncSession, source_id: UUID
) -> SourceToCheck | None:
    """The address of source_id and the snapshot of its newest text version, none once
    it is gone or has no text"""
    newest = (
        _newest_text(source_id)
        .with_only_columns(models.ResearchSourceVersion.snapshot_id)
        .scalar_subquery()
    )
    found = (
        await session.execute(
            select(models.ResearchSource.address, newest.label("snapshot_id")).where(
                models.ResearchSource.id == source_id, newest.is_not(None)
            )
        )
    ).first()
    return None if found is None else SourceToCheck.model_validate(found._asdict())


async def create_source_version(
    session: AsyncSession, source_id: UUID, snapshot: Snapshot
) -> int | None:
    """Stores snapshot once and adds it as source_id's next version, refreshing each
    user citing older text, unless it is the newest text version's text; the version,
    None when another text holds the snapshot's id"""
    if not await _insert_snapshot(session, snapshot):
        return None
    return await _version(session, source_id, snapshot.snapshot_id, snapshot.kind)


async def create_refresh(session: AsyncSession, user_id: UUID, source_id: UUID) -> bool:
    """Adds a citations.refresh message to the outbox for user_id when user_id's cited
    reads point to an older text version of source_id with other text than its newest;
    whether it did"""
    users = _outdated_users(source_id).subquery()
    if await session.scalar(select(users).where(users.c.user_id == user_id)) is None:
        return False
    await create_outbox_messages(
        session, [CitationRefreshPayload(user_id=user_id, source_id=source_id)]
    )
    return True


async def create_refresh_tomorrow(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, source_id: UUID
) -> None:
    """Adds a citations.refresh message for user_id's outdated citation of source_id,
    sent the next midnight UTC, and makes the citation itself due a day after that"""
    async with sessions.begin() as session:
        moved = await session.scalar(
            update(models.OutdatedCitation)
            .where(
                models.OutdatedCitation.user_id == user_id,
                models.OutdatedCitation.source_id == source_id,
            )
            .values(next_attempt_at=_NEXT_MIDNIGHT + timedelta(days=1))
            .returning(models.OutdatedCitation.source_id)
        )
        if moved is not None:
            await create_outbox_messages(
                session,
                [CitationRefreshPayload(user_id=user_id, source_id=source_id)],
                _NEXT_MIDNIGHT,
            )


async def lock_due_outdated_citation(
    session: AsyncSession,
) -> models.OutdatedCitation | None:
    """Locks the longest due outdated citation no other process holds for the
    session's transaction, none when no outdated citation is due"""
    return await session.scalar(
        select(models.OutdatedCitation)
        .where(models.OutdatedCitation.next_attempt_at <= func.now())
        .order_by(models.OutdatedCitation.next_attempt_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


async def update_outdated_citation(
    session: AsyncSession, outdated_citation: models.OutdatedCitation
) -> None:
    """Records how many times outdated_citation was tried again, due again the next
    midnight UTC"""
    outdated_citation.next_attempt_at = _NEXT_MIDNIGHT
    await session.flush()


async def delete_outdated_citation(
    session: AsyncSession, user_id: UUID, source_id: UUID
) -> None:
    """Deletes user_id's outdated citation of source_id, so no refresh is sent again"""
    await session.execute(
        delete(models.OutdatedCitation).where(
            models.OutdatedCitation.user_id == user_id,
            models.OutdatedCitation.source_id == source_id,
        )
    )


async def delete_run_outdated_citation(
    sessions: async_sessionmaker[AsyncSession], run_id: str, source_id: UUID
) -> None:
    """Deletes run_id's user's outdated citation of source_id, so no refresh is sent
    again"""
    async with sessions.begin() as session:
        await session.execute(
            delete(models.OutdatedCitation).where(
                models.OutdatedCitation.user_id == _run_user(run_id),
                models.OutdatedCitation.source_id == source_id,
            )
        )


async def uncite_reads(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    source_id: UUID,
    cited: Collection[str],
) -> None:
    """Marks uncited the reads of source_id by run_id's user's runs that ended before
    run_id started whose snapshot isn't one of cited"""
    run = aliased(Run)
    async with sessions.begin() as session:
        await session.execute(
            update(models.ResearchRead)
            .where(
                models.ResearchRead.source_id == source_id,
                models.ResearchRead.cited,
                models.ResearchRead.run_id.in_(
                    select(Run.id)
                    .join(Thread, Thread.id == Run.thread_id)
                    .where(
                        Thread.user_id == _run_user(run_id),
                        Run.finished_at
                        < select(run.started_at)
                        .where(run.id == run_id)
                        .scalar_subquery(),
                    )
                ),
                _READ_VERSION,
                models.ResearchSourceVersion.snapshot_id.not_in(cited),
            )
            .values(cited=False)
        )


async def delete_uncited_reads(session: AsyncSession, keep: timedelta) -> None:
    """Deletes each uncited read no other process holds whose run is gone or ended more
    than keep ago"""
    await session.execute(
        delete(models.ResearchRead).where(
            models.ResearchRead.id.in_(
                select(models.ResearchRead.id)
                .where(
                    ~models.ResearchRead.cited,
                    or_(
                        models.ResearchRead.run_id.is_(None),
                        models.ResearchRead.run_id.in_(
                            select(Run.id).where(Run.finished_at < func.now() - keep)
                        ),
                    ),
                )
                .with_for_update(skip_locked=True)
            )
        )
    )


async def list_unread_sources(session: AsyncSession) -> list[UUID]:
    """The sources no read and no quiz citation points to"""
    return list(await session.scalars(select(models.ResearchSource.id).where(_UNREAD)))


async def delete_unread_source(session: AsyncSession, source_id: UUID) -> None:
    """Deletes source_id with its versions, its check and its outdated citations, unless
    a read or a quiz citation points to it by now"""
    await session.execute(
        delete(models.ResearchSource).where(
            models.ResearchSource.id == source_id, _UNREAD
        )
    )


async def list_unused_snapshots(session: AsyncSession) -> list[str]:
    """The snapshots no version points to"""
    return list(
        await session.scalars(select(models.ResearchSnapshot.id).where(_UNUSED))
    )


async def delete_unused_snapshot(session: AsyncSession, snapshot_id: str) -> None:
    """Deletes snapshot_id, unless a version points to it by now"""
    await session.execute(
        delete(models.ResearchSnapshot).where(
            models.ResearchSnapshot.id == snapshot_id, _UNUSED
        )
    )


async def count_refresh_tokens(
    sessions: async_sessionmaker[AsyncSession],
    run_id: str,
    since: datetime,
    currency: str,
) -> int:
    """The tokens the runs on run_id's user's source refresh thread wrote and read
    since since, only in calls paid in currency"""
    async with sessions() as session:
        return (
            await session.execute(
                select(
                    func.coalesce(
                        func.sum(
                            RunModelUsage.input_tokens + RunModelUsage.output_tokens
                        ),
                        0,
                    )
                )
                .join(Run, Run.id == RunModelUsage.run_id)
                .join(Thread, Thread.id == Run.thread_id)
                .where(
                    Thread.user_id == _run_user(run_id),
                    Thread.kind == ThreadKind.background,
                    Thread.subject == BackgroundWork.source_refresh,
                    RunModelUsage.created_at >= since,
                    RunModelUsage.currency == currency,
                )
            )
        ).scalar_one()
