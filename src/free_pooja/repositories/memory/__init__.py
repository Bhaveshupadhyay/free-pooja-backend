"""In-memory adapters for the persistence ports.

Used by the test suite and handy for running the API without a database. They follow
the same contract as the Postgres adapters, including all-or-nothing commits.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from types import TracebackType
from typing import Self

from free_pooja.domain.enums import JobStage
from free_pooja.domain.models import Job, Order, OrderEvent, Recording


@dataclass
class InMemoryStore:
    orders: dict[uuid.UUID, Order] = field(default_factory=dict)
    recordings: dict[tuple[uuid.UUID, str], Recording] = field(default_factory=dict)
    jobs: dict[tuple[uuid.UUID, str], Job] = field(default_factory=dict)
    events: list[OrderEvent] = field(default_factory=list)
    last_job_id: int = 0


class _Orders:
    def __init__(self, store: InMemoryStore) -> None:
        self._s = store

    async def add(self, order: Order) -> None:
        if order.created_at is None:
            order.created_at = order.last_activity_at
        self._s.orders[order.id] = copy.deepcopy(order)

    async def get(self, order_id: uuid.UUID) -> Order | None:
        order = self._s.orders.get(order_id)
        return copy.deepcopy(order) if order else None

    async def get_for_update(self, order_id: uuid.UUID) -> Order | None:
        return await self.get(order_id)

    async def save(self, order: Order) -> None:
        if order.id not in self._s.orders:
            raise LookupError(f"order {order.id} does not exist")
        self._s.orders[order.id] = copy.deepcopy(order)

    async def short_code_exists(self, short_code: str) -> bool:
        return any(o.short_code == short_code for o in self._s.orders.values())

    async def count_created_by_ip_since(self, ip_hash: str, since: datetime) -> int:
        return sum(
            1
            for o in self._s.orders.values()
            if o.ip_hash == ip_hash and o.created_at is not None and o.created_at >= since
        )


class _Recordings:
    def __init__(self, store: InMemoryStore) -> None:
        self._s = store

    async def upsert(self, recording: Recording) -> None:
        self._s.recordings[(recording.order_id, recording.slot.value)] = copy.deepcopy(recording)

    async def list_for_order(self, order_id: uuid.UUID) -> list[Recording]:
        return [copy.deepcopy(r) for (oid, _), r in self._s.recordings.items() if oid == order_id]


class _Jobs:
    def __init__(self, store: InMemoryStore) -> None:
        self._s = store

    async def enqueue(self, job: Job) -> None:
        key = (job.order_id, job.stage.value)
        if key in self._s.jobs:
            return
        stored = copy.deepcopy(job)
        self._s.last_job_id += 1
        stored.id = self._s.last_job_id
        self._s.jobs[key] = stored

    async def get(self, order_id: uuid.UUID, stage: JobStage) -> Job | None:
        job = self._s.jobs.get((order_id, stage.value))
        return copy.deepcopy(job) if job else None


class _Events:
    def __init__(self, store: InMemoryStore) -> None:
        self._s = store

    async def add_many(self, events: list[OrderEvent]) -> None:
        self._s.events.extend(copy.deepcopy(events))


class InMemoryUnitOfWork:
    orders: _Orders
    recordings: _Recordings
    jobs: _Jobs
    events: _Events

    def __init__(self, store: InMemoryStore) -> None:
        self._store = store
        self._snapshot: InMemoryStore | None = None

    async def __aenter__(self) -> Self:
        self._snapshot = copy.deepcopy(self._store)
        self.orders = _Orders(self._store)
        self.recordings = _Recordings(self._store)
        self.jobs = _Jobs(self._store)
        self.events = _Events(self._store)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.rollback()

    async def commit(self) -> None:
        self._snapshot = copy.deepcopy(self._store)

    async def rollback(self) -> None:
        if self._snapshot is not None:
            snap = self._snapshot
            self._store.orders = snap.orders
            self._store.recordings = snap.recordings
            self._store.jobs = snap.jobs
            self._store.events = snap.events
            self._store.last_job_id = snap.last_job_id
            self._snapshot = copy.deepcopy(snap)


class InMemoryUnitOfWorkFactory:
    def __init__(self, store: InMemoryStore | None = None) -> None:
        self.store = store or InMemoryStore()

    def __call__(self) -> InMemoryUnitOfWork:
        return InMemoryUnitOfWork(self.store)
