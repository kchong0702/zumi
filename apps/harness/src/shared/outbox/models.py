from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import BigInteger, Identity, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, EnumText
from src.db.mixins import AuditMixin
from src.shared.outbox.enums import Subject


class OutboxMessage(AuditMixin, Base):
    """Each message a committed change announces, to another service or the harness
    itself, written in the change's transaction and deleted once it is handled"""

    __tablename__ = "outbox"
    __table_args__ = (
        Index("ix_outbox_subject_next_attempt_at", "subject", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subject: Mapped[Subject] = mapped_column(EnumText(Subject))
    message: Mapped[dict[str, JsonValue]]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())
