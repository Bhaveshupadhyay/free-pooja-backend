"""Postgres adapters for the persistence ports."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from free_pooja.db.tables import JobRow, OrderEventRow, OrderRecordingRow, OrderRow
from free_pooja.domain.enums import JobStage, JobStatus
from free_pooja.domain.models import Job, Order, OrderEvent, Recording
from free_pooja.repositories.sqlalchemy.mappers import (
    order_to_row,
    row_to_order,
    row_to_recording,
)


class SqlOrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, order: Order) -> None:
        self._session.add(order_to_row(order))
        await self._session.flush()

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

    async def short_code_exists(self, short_code: str) -> bool:
        stmt = select(exists().where(OrderRow.short_code == short_code))
        return bool((await self._session.execute(stmt)).scalar())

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
        self._session.add_all(
            [
                OrderEventRow(
                    order_id=e.order_id,
                    session_id=e.session_id,
                    event=e.name,
                    detail=e.detail,
                    **({"at": e.at} if e.at else {}),
                )
                for e in events
            ]
        )
        await self._session.flush()
