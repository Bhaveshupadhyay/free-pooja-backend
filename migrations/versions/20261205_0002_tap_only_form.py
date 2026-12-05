"""Tap-only form: spoken details are no longer typed.

The name/parent/gotra/city text columns become optional (kept for a later
speech-to-text step), and the form's "family names too?" choice is stored as has_family.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPOKEN_COLUMNS = ("name", "parent_name", "gotra", "city")


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("has_family", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    # Orders created with the old typed form keep their meaning.
    op.execute(
        "UPDATE orders SET has_family = true "
        "WHERE family_names IS NOT NULL AND btrim(family_names) <> ''"
    )
    for column in SPOKEN_COLUMNS:
        op.alter_column("orders", column, existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    orders = sa.table("orders", *(sa.column(c, sa.Text()) for c in SPOKEN_COLUMNS))
    for column in SPOKEN_COLUMNS:
        col = orders.c[column]
        op.execute(orders.update().where(col.is_(None)).values({col: ""}))
        op.alter_column("orders", column, existing_type=sa.Text(), nullable=False)
    op.drop_column("orders", "has_family")
