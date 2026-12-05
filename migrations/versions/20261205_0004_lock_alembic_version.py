"""Turn on row level security for alembic_version.

Supabase's public API can read and write every table in the public schema that has row
level security off. The app's tables already have it on with no policies; this closes
the last one, so nobody with the public key can change the recorded migration version.
The migration runner connects as the table owner, which RLS does not restrict.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("ALTER TABLE alembic_version DISABLE ROW LEVEL SECURITY")
