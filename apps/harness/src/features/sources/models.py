from datetime import datetime, timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.features.sources.enums import ResearchSourceCheckStatus, SourceKind
from src.shared.author.enums import Author


class ResearchSnapshot(AuditMixin, Base):
    """Each distinct content a run read, stored once: a source's text, a search result's
    text or a saved image, by the id citations name"""

    __tablename__ = "research_snapshots"

    id: Mapped[str] = mapped_column(primary_key=True)
    hash: Mapped[str]
    kind: Mapped[SourceKind] = mapped_column(EnumText(SourceKind))
    title: Mapped[str | None]
    author: Mapped[str | None]
    licence: Mapped[str | None]
    doi: Mapped[str | None]
    text: Mapped[str | None]
    page_notes: Mapped[list[dict[str, JsonValue]]] = mapped_column(
        server_default=text("'[]'::jsonb")
    )
    ocr_lines: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default="{}")


class ResearchSource(AuditMixin, Base):
    """Each address a run read, shared by all users: a link without its fragment and
    tracking parameters, or asset: and an upload's SHA-256, with the address as first
    given, without its user and tracking parameters, to download again"""

    __tablename__ = "research_sources"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    normalized_address: Mapped[str] = mapped_column(unique=True)
    address: Mapped[str]


class ResearchSourceVersion(AuditMixin, Base):
    """What a source gave at one time, numbered from 1"""

    __tablename__ = "research_source_versions"
    __table_args__ = (Index("ix_research_source_versions_snapshot_id", "snapshot_id"),)

    source_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_sources.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("research_snapshots.id"))
    fetched_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchRead(AuditMixin, Base):
    """Each version of a source a run read, and whether the run cited it"""

    __tablename__ = "research_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_id", "version"],
            [
                "research_source_versions.source_id",
                "research_source_versions.version",
            ],
        ),
        UniqueConstraint("run_id", "source_id", "version"),
        Index("ix_research_reads_source_id_version", "source_id", "version"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    source_id: Mapped[UUID]
    version: Mapped[int]
    found_by: Mapped[Author] = mapped_column(EnumText(Author))
    cited: Mapped[bool] = mapped_column(server_default=text("false"))
    read_at: Mapped[datetime] = mapped_column(server_default=func.now())
    file_id: Mapped[str | None]


class ResearchSourceCheck(AuditMixin, Base):
    """When each cited source is next checked for new text, the gap after that check and
    what the last one found"""

    __tablename__ = "research_source_checks"
    __table_args__ = (
        Index("ix_research_source_checks_next_check_at", "next_check_at"),
    )

    source_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_sources.id", ondelete="CASCADE"), primary_key=True
    )
    next_check_at: Mapped[datetime]
    check_every: Mapped[timedelta]
    last_checked_at: Mapped[datetime | None]
    status: Mapped[ResearchSourceCheckStatus | None] = mapped_column(
        EnumText(ResearchSourceCheckStatus)
    )
    snapshot_id: Mapped[str | None]
    etag: Mapped[str | None]
    last_modified: Mapped[str | None]


class OutdatedCitation(AuditMixin, Base):
    """Each user who still cites an old version of a changed source, how often updating
    their notes was tried again and when it is next tried"""

    __tablename__ = "outdated_citations"
    __table_args__ = (
        Index("ix_outdated_citations_next_attempt_at", "next_attempt_at"),
    )

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    source_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_sources.id", ondelete="CASCADE"), primary_key=True
    )
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime]
