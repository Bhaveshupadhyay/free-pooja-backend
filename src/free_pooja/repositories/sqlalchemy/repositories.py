"""Postgres adapters for the persistence ports."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from free_pooja.db.tables import (
    JobRow,
    OrderEventRow,
    OrderRecordingRow,
    OrderRow,
    SiteSettingsRow,
    StorageCleanupRow,
)
from free_pooja.domain.enums import JobStage, JobStatus
from free_pooja.domain.errors import DuplicateIdempotencyKeyError, ShortCodeTakenError
from free_pooja.domain.models import Job, Order, OrderEvent, Recording, SiteSettings
from free_pooja.repositories.sqlalchemy.mappers import (
    order_to_row,
    row_to_order,
    row_to_recording,
)


class SqlOrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, order: Order) -> None:
        # A savepoint, so a unique violation leaves the outer transaction usable and the
        # service can retry with another short code.
        try:
            async with self._session.begin_nested():
                self._session.add(order_to_row(order))
                await self._session.flush()
        except IntegrityError as exc:
            constraint = _violated_constraint(exc)
            if constraint == "uq_orders_short_code":
                raise ShortCodeTakenError(order.short_code) from exc
            if constraint == "uq_orders_idempotency_key_hash":
                raise DuplicateIdempotencyKeyError() from exc
            raise

    async def lock_ip_quota(self, ip_hash: str) -> None:
        # Transaction-scoped advisory lock keyed on the IP hash: concurrent creates from
        # one IP count and insert one after another, so the hourly cap holds.
        await _advisory_xact_lock(self._session, f"orders-per-ip:{ip_hash}")

    async def get_by_idempotency_key(self, key_hash: str) -> Order | None:
        stmt = select(OrderRow).where(OrderRow.idempotency_key_hash == key_hash).with_for_update()
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return row_to_order(row) if row else None

    async def get(self, order_id: uuid.UUID) -> Order | None:
        row = await self._session.get(OrderRow, order_id)
        return row_to_order(row) if row else None

    async def get_for_update(self, order_id: uuid.UUID) -> Order | None:
        """Row lock so concurrent requests on one order (double taps) serialise."""
        stmt = select(OrderRow).where(OrderRow.id == order_id).with_for_update()
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return row_to_order(row) if row else None

    async def save(self, order: Order) -> None:
        row = await self._session.get(OrderRow, order.id)
        if row is None:
            raise LookupError(f"order {order.id} does not exist")
        order_to_row(order, row)
        await self._session.flush()

    async def count_created_by_ip_since(self, ip_hash: str, since: datetime) -> int:
        stmt = select(func.count()).where(OrderRow.ip_hash == ip_hash, OrderRow.created_at >= since)
        return int((await self._session.execute(stmt)).scalar_one())


class SqlRecordingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert(self, recording: Recording) -> None:
        values: dict[str, Any] = {
            "order_id": recording.order_id,
            "slot": recording.slot.value,
            "storage_key": recording.storage_key,
            "mime": recording.mime,
            "size_bytes": recording.size_bytes,
            "duration_s": recording.duration_s,
            "speech_s": recording.speech_s,
        }
        stmt = insert(OrderRecordingRow).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[OrderRecordingRow.order_id, OrderRecordingRow.slot],
            set_={
                "storage_key": stmt.excluded.storage_key,
                "mime": stmt.excluded.mime,
                "size_bytes": stmt.excluded.size_bytes,
                "duration_s": stmt.excluded.duration_s,
                "speech_s": None,
                "uploaded_at": func.now(),
            },
        )
        await self._session.execute(stmt)

    async def list_for_order(self, order_id: uuid.UUID) -> list[Recording]:
        stmt = select(OrderRecordingRow).where(OrderRecordingRow.order_id == order_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [row_to_recording(row) for row in rows]

    async def key_in_use(self, storage_key: str) -> bool:
        stmt = select(exists().where(OrderRecordingRow.storage_key == storage_key))
        return bool((await self._session.execute(stmt)).scalar())


class SqlJobQueue:
    """Producer side of the Postgres queue.

    Workers claim with FOR UPDATE SKIP LOCKED (design 5.2).
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, job: Job) -> None:
        values: dict[str, Any] = {
            "order_id": job.order_id,
            "stage": job.stage.value,
            "status": job.status.value,
            "priority": job.priority,
            "max_attempts": job.max_attempts,
        }
        if job.run_after is not None:
            values["run_after"] = job.run_after
        stmt = (
            insert(JobRow)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_jobs_order_id_stage")
        )
        await self._session.execute(stmt)

    async def get(self, order_id: uuid.UUID, stage: JobStage) -> Job | None:
        stmt = select(JobRow).where(JobRow.order_id == order_id, JobRow.stage == stage.value)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return Job(
            id=row.id,
            order_id=row.order_id,
            stage=JobStage(row.stage),
            status=JobStatus(row.status),
            priority=row.priority,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            run_after=row.run_after,
            last_error=row.last_error,
        )


class SqlEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_many(self, events: list[OrderEvent]) -> None:
        if not events:
            return
        rows: list[dict[str, Any]] = [
            {
                "order_id": e.order_id,
                "session_id": e.session_id,
                "event": e.name,
                "detail": e.detail,
                "at": e.at if e.at is not None else func.now(),
                "client_event_id": e.client_event_id,
                "ip_hash": e.ip_hash,
                "received_at": e.received_at if e.received_at is not None else func.now(),
            }
            for e in events
        ]
        # Events already stored under the same client_event_id (a retried batch) are skipped.
        stmt = (
            insert(OrderEventRow)
            .values(rows)
            .on_conflict_do_nothing(index_elements=[OrderEventRow.client_event_id])
        )
        await self._session.execute(stmt)

    async def count_anonymous_by_ip_since(self, ip_hash: str, since: datetime) -> int:
        stmt = select(func.count()).where(
            OrderEventRow.ip_hash == ip_hash,
            OrderEventRow.order_id.is_(None),
            OrderEventRow.received_at >= since,
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def existing_client_ids(self, ids: list[uuid.UUID]) -> set[uuid.UUID]:
        if not ids:
            return set()
        stmt = select(OrderEventRow.client_event_id).where(OrderEventRow.client_event_id.in_(ids))
        return {i for i in (await self._session.execute(stmt)).scalars() if i is not None}

    async def lock_ip_quota(self, ip_hash: str) -> None:
        # Separate key space from order creation, so the two never wait on each other.
        await _advisory_xact_lock(self._session, f"events-per-ip:{ip_hash}")


class SqlStorageCleanupQueue:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, key: str) -> None:
        stmt = insert(StorageCleanupRow).values(storage_key=key).on_conflict_do_nothing()
        await self._session.execute(stmt)

    async def claim(self, key: str) -> bool:
        # DELETE waits on a sweeper's row lock; if the sweeper deleted the row, 0 rows.
        stmt = (
            delete(StorageCleanupRow)
            .where(StorageCleanupRow.storage_key == key)
            .returning(StorageCleanupRow.storage_key)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def claim_stale(self, before: datetime, limit: int) -> list[str]:
        stmt = (
            select(StorageCleanupRow.storage_key)
            .where(StorageCleanupRow.created_at < before)
            .order_by(StorageCleanupRow.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.execute(stmt)).scalars())


class SqlSiteSettingsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self) -> SiteSettings:
        row = await self._session.get(SiteSettingsRow, 1)
        if row is None:
            return SiteSettings()
        return SiteSettings(
            upi_payee_address=row.upi_payee_address,
            upi_payee_name=row.upi_payee_name,
            upi_qr_payload=row.upi_qr_payload,
        )


async def _advisory_xact_lock(session: AsyncSession, key: str) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
    )


def _violated_constraint(exc: IntegrityError) -> str | None:
    diag = getattr(exc.orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    if isinstance(name, str):
        return name
    message = str(exc.orig)
    for candidate in ("uq_orders_short_code", "uq_orders_idempotency_key_hash"):
        if candidate in message:
            return candidate
    return None
