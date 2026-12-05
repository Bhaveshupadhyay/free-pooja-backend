"""Initial MVP schema: orders, order_recordings, jobs, order_events.

Row-level security is switched on with no policies, so Supabase's public `anon` and
`authenticated` roles (used by its auto-generated REST API) can read nothing. The API
connects as the database owner, which bypasses RLS.

Revision ID: 0001
Revises:
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("short_code", sa.String(12), nullable=False),
        sa.Column("access_token_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False, server_default="web"),
        sa.Column("mode", sa.String(16), nullable=False, server_default="voice"),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_dev", sa.Text()),
        sa.Column("parent_name", sa.Text(), nullable=False),
        sa.Column("parent_name_dev", sa.Text()),
        sa.Column("gotra", sa.Text(), nullable=False),
        sa.Column("gotra_dev", sa.Text()),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("city_dev", sa.Text()),
        sa.Column("place_form", sa.String(16), nullable=False),
        sa.Column("family_names", sa.Text()),
        sa.Column("family_names_dev", sa.Text()),
        sa.Column("gender", sa.String(1), nullable=False),
        sa.Column("intention", sa.String(16), nullable=False),
        sa.Column("suite", sa.String(48), nullable=False),
        sa.Column("asset_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("ip_hash", sa.String(64)),
        sa.Column("session_id", sa.String(64)),
        sa.Column("phone_hash", sa.String(64)),
        sa.Column("wa_message_at", sa.DateTime(timezone=True)),
        sa.Column("muhurat_at", sa.DateTime(timezone=True)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("dakshina_tap", sa.String(16)),
        sa.Column(
            "dakshina_paid_claimed", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("sankalp_started_at", sa.DateTime(timezone=True)),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("last_activity_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("gender IN ('m','f')", name="ck_orders_gender"),
        sa.CheckConstraint("place_form IN ('nagare','grame')", name="ck_orders_place_form"),
        sa.CheckConstraint("mode IN ('voice','read_along')", name="ck_orders_mode"),
        sa.UniqueConstraint("short_code", name="uq_orders_short_code"),
    )
    op.create_index("ix_orders_status", "orders", ["status"])
    op.create_index("ix_orders_ip_hash_created_at", "orders", ["ip_hash", "created_at"])
    op.create_index("ix_orders_phone_hash_created_at", "orders", ["phone_hash", "created_at"])

    op.create_table(
        "order_recordings",
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "orders.id", ondelete="CASCADE", name="fk_order_recordings_order_id_orders"
            ),
            nullable=False,
        ),
        sa.Column("slot", sa.String(16), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("mime", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("duration_s", sa.Float()),
        sa.Column("speech_s", sa.Float()),
        sa.Column(
            "uploaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("order_id", "slot", name="pk_order_recordings"),
    )

    op.create_table(
        "jobs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE", name="fk_jobs_order_id_orders"),
            nullable=False,
        ),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ready"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column(
            "run_after", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("leased_by", sa.Text()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("order_id", "stage", name="uq_jobs_order_id_stage"),
    )
    op.create_index(
        "ix_jobs_ready",
        "jobs",
        ["stage", "priority", "run_after"],
        postgresql_where=sa.text("status = 'ready'"),
    )

    op.create_table(
        "order_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE", name="fk_order_events_order_id_orders"),
        ),
        sa.Column("session_id", sa.String(64)),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column(
            "detail", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_order_events_order_id_at", "order_events", ["order_id", "at"])
    op.create_index("ix_order_events_event_at", "order_events", ["event", "at"])

    op.execute("ALTER TABLE orders ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE order_recordings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE jobs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE order_events ENABLE ROW LEVEL SECURITY")

    # Keep updated_at honest even for writes that bypass the ORM (workers, SQL console).
    op.execute(
        """
        CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          NEW.updated_at = now();
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER orders_set_updated_at BEFORE UPDATE ON orders "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS orders_set_updated_at ON orders")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
    op.drop_table("order_events")
    op.drop_table("jobs")
    op.drop_table("order_recordings")
    op.drop_table("orders")
