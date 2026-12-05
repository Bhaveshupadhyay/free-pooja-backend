"""SQLAlchemy table definitions (persistence only; the rules live in `domain.models`).

Alembic migrations in `migrations/` are the source of truth for the live schema; keep
this file in step with them (`alembic revision --autogenerate` diffs the two).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


TimestampTZ = DateTime(timezone=True)


class OrderRow(Base):
    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    short_code: Mapped[str] = mapped_column(String(12), unique=True)
    access_token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), index=True)
    channel: Mapped[str] = mapped_column(String(16), server_default="web")
    mode: Mapped[str] = mapped_column(String(16), server_default="voice")

    # Form choices + spoken details as text (empty in the MVP; personal data: never log).
    name: Mapped[str | None] = mapped_column(Text)
    name_dev: Mapped[str | None] = mapped_column(Text)
    parent_name: Mapped[str | None] = mapped_column(Text)
    parent_name_dev: Mapped[str | None] = mapped_column(Text)
    gotra: Mapped[str | None] = mapped_column(Text)
    gotra_dev: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    city_dev: Mapped[str | None] = mapped_column(Text)
    place_form: Mapped[str] = mapped_column(String(16))
    has_family: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    family_names: Mapped[str | None] = mapped_column(Text)
    family_names_dev: Mapped[str | None] = mapped_column(Text)
    gender: Mapped[str] = mapped_column(String(1))
    intention: Mapped[str] = mapped_column(String(16))
    suite: Mapped[str] = mapped_column(String(48))

    asset_version: Mapped[int] = mapped_column(Integer, server_default="1")
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    session_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)

    # WhatsApp + delivery (filled in by later phases).
    phone_hash: Mapped[str | None] = mapped_column(String(64))
    wa_message_at: Mapped[datetime | None] = mapped_column(TimestampTZ)
    muhurat_at: Mapped[datetime | None] = mapped_column(TimestampTZ)
    delivered_at: Mapped[datetime | None] = mapped_column(TimestampTZ)

    dakshina_tap: Mapped[str | None] = mapped_column(String(16))
    dakshina_paid_claimed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    created_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        TimestampTZ, server_default=func.now(), onupdate=func.now()
    )
    sankalp_started_at: Mapped[datetime | None] = mapped_column(TimestampTZ)
    confirmed_at: Mapped[datetime | None] = mapped_column(TimestampTZ)
    last_activity_at: Mapped[datetime | None] = mapped_column(TimestampTZ)

    __table_args__ = (
        CheckConstraint("gender IN ('m','f')", name="gender"),
        CheckConstraint("place_form IN ('nagare','grame')", name="place_form"),
        CheckConstraint("mode IN ('voice','read_along')", name="mode"),
        Index("ix_orders_ip_hash_created_at", "ip_hash", "created_at"),
        Index("ix_orders_phone_hash_created_at", "phone_hash", "created_at"),
    )


class OrderRecordingRow(Base):
    __tablename__ = "order_recordings"

    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    slot: Mapped[str] = mapped_column(String(16), primary_key=True)
    storage_key: Mapped[str] = mapped_column(Text)
    mime: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[float | None] = mapped_column(Float)
    speech_s: Mapped[float | None] = mapped_column(Float)
    uploaded_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())


class JobRow(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE")
    )
    stage: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), server_default="ready")
    priority: Mapped[int] = mapped_column(Integer, server_default="100")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, server_default="5")
    run_after: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())
    leased_by: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(TimestampTZ)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("order_id", "stage", name="uq_jobs_order_id_stage"),
        Index(
            "ix_jobs_ready",
            "stage",
            "priority",
            "run_after",
            postgresql_where=text("status = 'ready'"),
        ),
    )


class OrderEventRow(Base):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE")
    )
    session_id: Mapped[str | None] = mapped_column(String(64))
    event: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())
    client_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())

    __table_args__ = (
        Index("ix_order_events_order_id_at", "order_id", "at"),
        Index("ix_order_events_event_at", "event", "at"),
        Index("ix_order_events_ip_hash_received_at", "ip_hash", "received_at"),
    )


class StorageCleanupRow(Base):
    """Object keys that may exist without a recording row: upload attempts not yet
    published, and replaced clips. `python -m free_pooja.cleanup` drains it."""

    __tablename__ = "storage_cleanup"

    storage_key: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())


class SiteSettingsRow(Base):
    """One row (id 1) of site values the team edits in the database, no redeploy needed.

    NULL means "use the environment's value". An empty upi_qr_payload means "no QR".
    """

    __tablename__ = "site_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="one_row"),
        CheckConstraint(
            "upi_payee_address IS NULL OR upi_payee_address ~ '^[^@[:space:]]+@[^@[:space:]]+$'",
            name="upi_payee_address",
        ),
        CheckConstraint(
            "upi_payee_name IS NULL OR length(btrim(upi_payee_name)) > 0",
            name="upi_payee_name",
        ),
        CheckConstraint(
            "upi_qr_payload IS NULL OR upi_qr_payload = '' OR upi_qr_payload LIKE 'upi://pay?%'",
            name="upi_qr_payload",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default="1")
    upi_payee_address: Mapped[str | None] = mapped_column(Text)
    upi_payee_name: Mapped[str | None] = mapped_column(Text)
    upi_qr_payload: Mapped[str | None] = mapped_column(Text)
