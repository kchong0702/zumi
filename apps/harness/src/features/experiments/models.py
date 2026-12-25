from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db.base import Base, EnumText
from src.features.experiments.enums import Comparison, ExperimentAuthor, Verdict


class Experiment(Base):
    """Each experiment declared before it runs: its hypothesis, prediction, metric and
    the code its runs execute, a new row whenever the code changes"""

    __tablename__ = "experiments"
    __table_args__ = (Index("ix_experiments_user_id_name", "user_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID]
    name: Mapped[str]
    hypothesis: Mapped[str]
    metric_name: Mapped[str]
    operator: Mapped[Comparison] = mapped_column(EnumText(Comparison))
    threshold: Mapped[float]
    script_path: Mapped[str]
    files: Mapped[dict[str, str]] = mapped_column(JSONB)
    code_sha256: Mapped[str]
    created_by: Mapped[ExperimentAuthor] = mapped_column(EnumText(ExperimentAuthor))
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ExperimentRun(Base):
    """The log of every experiment run: what its code printed, the metrics it wrote and
    its verdict"""

    __tablename__ = "experiment_runs"
    __table_args__ = (Index("ix_experiment_runs_experiment_id", "experiment_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    experiment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("experiments.id", ondelete="CASCADE")
    )
    started_by: Mapped[ExperimentAuthor] = mapped_column(EnumText(ExperimentAuthor))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]
    exit_code: Mapped[int]
    output: Mapped[str]
    metrics: Mapped[dict[str, float]] = mapped_column(JSONB)
    verdict: Mapped[Verdict] = mapped_column(EnumText(Verdict))
    error: Mapped[str | None]

    experiment: Mapped[Experiment] = relationship()
    """The experiment whose code ran"""


class ExperimentNote(Base):
    """The note each experiment the user added to one is in, and the run it shows"""

    __tablename__ = "experiment_notes"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    note_path: Mapped[str]
    experiment_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("experiment_runs.id", ondelete="CASCADE")
    )
    added_at: Mapped[datetime] = mapped_column(server_default=func.now())
