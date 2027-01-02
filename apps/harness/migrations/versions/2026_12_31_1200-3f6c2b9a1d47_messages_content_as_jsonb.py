"""messages content as jsonb

Revision ID: 3f6c2b9a1d47
Revises: 631259c5bdf5
Create Date: 2026-12-31 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3f6c2b9a1d47"
down_revision: str | Sequence[str] | None = "631259c5bdf5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "messages",
        "content",
        type_=postgresql.JSONB(astext_type=sa.Text()),
        existing_type=sa.Text(),
        existing_nullable=False,
        postgresql_using="to_jsonb(content)",
    )


def downgrade() -> None:
    op.alter_column(
        "messages",
        "content",
        type_=sa.Text(),
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        existing_nullable=False,
        postgresql_using="CASE jsonb_typeof(content) WHEN 'string' THEN content #>> '{}' "
        "ELSE content::text END",
    )
