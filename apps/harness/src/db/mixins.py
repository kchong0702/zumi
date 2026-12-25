from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Mapped, mapped_column

from src.app.actor import SYSTEM_ACTOR, current_actor


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    """When the row was created"""

    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now()
    )
    """When the row was last changed"""


class AuditMixin(TimestampMixin):
    created_by: Mapped[str] = mapped_column(
        default=current_actor, server_default=SYSTEM_ACTOR
    )
    """Who created the row, an actor string from actor.py"""

    updated_by: Mapped[str] = mapped_column(
        default=current_actor, onupdate=current_actor, server_default=SYSTEM_ACTOR
    )
    """Who last changed the row, an actor string from actor.py"""
