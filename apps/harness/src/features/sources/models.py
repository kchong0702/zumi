from datetime import datetime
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
from src.features.sources.enums import SourceFinder, SourceKind


class ResearchSnapshot(Base):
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
    file_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchSource(Base):
    """Each address a run read, shared by all users: a link without its fragment and
    tracking parameters, or asset: and an upload's SHA-256, with the address as first
    given, without its user and tracking parameters, to download again"""

    __tablename__ = "research_sources"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    normalized_address: Mapped[str] = mapped_column(unique=True)
    address: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchSourceVersion(Base):
    """What a source gave at one time, numbered from 1"""

    __tablename__ = "research_source_versions"
    __table_args__ = (Index("ix_research_source_versions_snapshot_id", "snapshot_id"),)

    source_id: Mapped[UUID] = mapped_column(
        ForeignKey("research_sources.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("research_snapshots.id"))
    fetched_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ResearchRead(Base):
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
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    source_id: Mapped[UUID]
    version: Mapped[int]
    found_by: Mapped[SourceFinder] = mapped_column(EnumText(SourceFinder))
    cited: Mapped[bool] = mapped_column(server_default=text("false"))
    read_at: Mapped[datetime] = mapped_column(server_default=func.now())
