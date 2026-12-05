"""Idempotent creates and events, per-IP event limit, retryable storage cleanup.

* orders.idempotency_key_hash: a retried POST /orders returns the first order.
* order_events.client_event_id: a retried event batch is not stored twice.
* order_events.ip_hash + received_at: anonymous events are limited per IP and hour.
* storage_cleanup: keys of replaced clips, queued in the same transaction that drops
  the reference, so a failed delete is retried instead of leaving audio behind.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("idempotency_key_hash", sa.String(64)))
    op.create_unique_constraint(
        "uq_orders_idempotency_key_hash", "orders", ["idempotency_key_hash"]
    )

    op.add_column("order_events", sa.Column("client_event_id", postgresql.UUID(as_uuid=True)))
    op.add_column("order_events", sa.Column("ip_hash", sa.String(64)))
    op.add_column(
        "order_events",
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_unique_constraint(
        "uq_order_events_client_event_id", "order_events", ["client_event_id"]
    )
    op.create_index(
        "ix_order_events_ip_hash_received_at", "order_events", ["ip_hash", "received_at"]
    )

    op.create_table(
        "storage_cleanup",
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("storage_key", name="pk_storage_cleanup"),
    )
    op.execute("ALTER TABLE storage_cleanup ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("storage_cleanup")
    op.drop_index("ix_order_events_ip_hash_received_at", table_name="order_events")
    op.drop_constraint("uq_order_events_client_event_id", "order_events", type_="unique")
    op.drop_column("order_events", "received_at")
    op.drop_column("order_events", "ip_hash")
    op.drop_column("order_events", "client_event_id")
    op.drop_constraint("uq_orders_idempotency_key_hash", "orders", type_="unique")
    op.drop_column("orders", "idempotency_key_hash")
