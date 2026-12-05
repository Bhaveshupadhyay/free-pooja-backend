"""site_settings: UPI payee values the team can change without a redeploy.

One row (id 1). A NULL column means "use the environment's value", so the row starts
empty and nothing changes until someone fills it in (e.g. in Supabase's table editor).
An empty upi_qr_payload means "no QR", overriding UPI_QR_PAYLOAD. Row level security is
on with no policies, like the other tables, so Supabase's public API can't read or edit it.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "site_settings",
        sa.Column("id", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("upi_payee_address", sa.Text()),
        sa.Column("upi_payee_name", sa.Text()),
        sa.Column("upi_qr_payload", sa.Text()),
        sa.CheckConstraint("id = 1", name=op.f("ck_site_settings_one_row")),
        sa.CheckConstraint(
            "upi_payee_address IS NULL OR upi_payee_address ~ '^[^@[:space:]]+@[^@[:space:]]+$'",
            name=op.f("ck_site_settings_upi_payee_address"),
        ),
        sa.CheckConstraint(
            "upi_payee_name IS NULL OR length(btrim(upi_payee_name)) > 0",
            name=op.f("ck_site_settings_upi_payee_name"),
        ),
        sa.CheckConstraint(
            "upi_qr_payload IS NULL OR upi_qr_payload = '' OR upi_qr_payload LIKE 'upi://pay?%'",
            name=op.f("ck_site_settings_upi_qr_payload"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_site_settings"),
    )
    op.execute("INSERT INTO site_settings (id) VALUES (1)")
    op.execute("ALTER TABLE site_settings ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("site_settings")
