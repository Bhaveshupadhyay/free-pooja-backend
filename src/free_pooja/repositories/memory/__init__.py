"""In-memory adapters for the persistence ports.

Used by the test suite and handy for running the API without a database. They follow
the same contract as the Postgres adapters, including all-or-nothing commits.

Each unit of work stages its writes privately and applies them to the shared store only
on commit, so a unit of work that rolls back discards its own writes and nothing else:
it can never undo changes another unit of work committed in the meantime.
"""

from __future__ import annotations

import asyncio
import copy
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Self

from free_pooja.domain.enums import JobStage
from free_pooja.domain.errors import DuplicateIdempotencyKeyError, ShortCodeTakenError
from free_pooja.domain.models import Job, Order, OrderEvent, Recording, SiteSettings


@dataclass
class InMemoryStore:
    orders: dict[uuid.UUID, Order] = field(default_factory=dict)
    recordings: dict[tuple[uuid.UUID, str], Recording] = field(default_factory=dict)
    jobs: dict[tuple[uuid.UUID, str], Job] = field(default_factory=dict)
    events: list[OrderEvent] = field(default_factory=list)
    # key -> time queued
    storage_cleanup: dict[str, datetime] = field(default_factory=dict)
    last_job_id: int = 0
    ip_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # Per-key row locks for the cleanup queue, like FOR UPDATE in Postgres.
    cleanup_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # The site_settings row; tests set it directly, like editing the table.
    site_settings: SiteSettings = field(default_factory=SiteSettings)


@dataclass
class _Pending:
    orders: dict[uuid.UUID, Order] = field(default_factory=dict)
    recordings: dict[tuple[uuid.UUID, str], Recording] = field(default_factory=dict)
    jobs: dict[tuple[uuid.UUID, str], Job] = field(default_factory=dict)
    events: list[OrderEvent] = field(default_factory=list)
    cleanup_added: dict[str, datetime] = field(default_factory=dict)
    cleanup_removed: set[str] = field(default_factory=set)


class _Orders:
    def __init__(
        self,
        store: InMemoryStore,
        pending: _Pending,
        lock_ip: Callable[[str], Awaitable[None]],
    ) -> None:
        self._s = store
        self._p = pending
        self._lock_ip = lock_ip

    def _visible(self) -> dict[uuid.UUID, Order]:
        return {**self._s.orders, **self._p.orders}

    async def add(self, order: Order) -> None:
        if order.created_at is None:
            order.created_at = order.last_activity_at
        for other in self._visible().values():
            if other.short_code == order.short_code:
                raise ShortCodeTakenError(order.short_code)
            if (
                order.idempotency_key_hash is not None
                and other.idempotency_key_hash == order.idempotency_key_hash
            ):
                raise DuplicateIdempotencyKeyError()
        self._p.orders[order.id] = copy.deepcopy(order)

    async def get(self, order_id: uuid.UUID) -> Order | None:
        order = self._visible().get(order_id)
        return copy.deepcopy(order) if order else None

    async def get_for_update(self, order_id: uuid.UUID) -> Order | None:
        return await self.get(order_id)

    async def get_by_idempotency_key(self, key_hash: str) -> Order | None:
        for order in self._visible().values():
            if order.idempotency_key_hash == key_hash:
                return copy.deepcopy(order)
        return None

    async def lock_ip_quota(self, ip_hash: str) -> None:
        # Held until the unit of work ends, like pg_advisory_xact_lock.
        await self._lock_ip(ip_hash)

    async def save(self, order: Order) -> None:
        if order.id not in self._visible():
            raise LookupError(f"order {order.id} does not exist")
        self._p.orders[order.id] = copy.deepcopy(order)

    async def count_created_by_ip_since(self, ip_hash: str, since: datetime) -> int:
        return sum(
            1
            for o in self._visible().values()
            if o.ip_hash == ip_hash and o.created_at is not None and o.created_at >= since
        )


class _Recordings:
    def __init__(self, store: InMemoryStore, pending: _Pending) -> None:
        self._s = store
        self._p = pending

    async def upsert(self, recording: Recording) -> None:
        self._p.recordings[(recording.order_id, recording.slot.value)] = copy.deepcopy(recording)

    async def list_for_order(self, order_id: uuid.UUID) -> list[Recording]:
        visible = {**self._s.recordings, **self._p.recordings}
        return [copy.deepcopy(r) for (oid, _), r in visible.items() if oid == order_id]

    async def key_in_use(self, storage_key: str) -> bool:
        visible = {**self._s.recordings, **self._p.recordings}
        return any(r.storage_key == storage_key for r in visible.values())


class _Jobs:
    def __init__(self, store: InMemoryStore, pending: _Pending) -> None:
        self._s = store
        self._p = pending

    async def enqueue(self, job: Job) -> None:
        key = (job.order_id, job.stage.value)
        if key in self._s.jobs or key in self._p.jobs:
            return
        self._p.jobs[key] = copy.deepcopy(job)

    async def get(self, order_id: uuid.UUID, stage: JobStage) -> Job | None:
        key = (order_id, stage.value)
        job = self._p.jobs.get(key) or self._s.jobs.get(key)
        return copy.deepcopy(job) if job else None


class _Events:
    def __init__(
        self,
        store: InMemoryStore,
        pending: _Pending,
        lock_ip: Callable[[str], Awaitable[None]],
    ) -> None:
        self._s = store
        self._p = pending
        self._lock_ip = lock_ip

    async def add_many(self, events: list[OrderEvent]) -> None:
        seen = {e.client_event_id for e in [*self._s.events, *self._p.events]}
        for event in events:
            if event.client_event_id is not None:
                if event.client_event_id in seen:
                    continue
                seen.add(event.client_event_id)
            self._p.events.append(copy.deepcopy(event))

    async def count_anonymous_by_ip_since(self, ip_hash: str, since: datetime) -> int:
        return sum(
            1
            for e in [*self._s.events, *self._p.events]
            if e.ip_hash == ip_hash
            and e.order_id is None
            and e.received_at is not None
            and e.received_at >= since
        )

    async def existing_client_ids(self, ids: list[uuid.UUID]) -> set[uuid.UUID]:
        stored = {e.client_event_id for e in [*self._s.events, *self._p.events]}
        return {i for i in ids if i in stored}

    async def lock_ip_quota(self, ip_hash: str) -> None:
        await self._lock_ip(f"events:{ip_hash}")


class _StorageCleanup:
    """Claimed and selected keys stay locked until the unit of work ends, as rows do."""

    def __init__(
        self,
        store: InMemoryStore,
        pending: _Pending,
        now: Callable[[], datetime],
        held: list[asyncio.Lock],
    ):
        self._s = store
        self._p = pending
        self._now = now
        self._held = held

    def _lock(self, key: str) -> asyncio.Lock:
        return self._s.cleanup_locks.setdefault(key, asyncio.Lock())

    def _visible(self) -> set[str]:
        return (set(self._s.storage_cleanup) | set(self._p.cleanup_added)) - (
            self._p.cleanup_removed
        )

    async def add(self, key: str) -> None:
        self._p.cleanup_removed.discard(key)
        self._p.cleanup_added[key] = self._now()

    async def claim(self, key: str) -> bool:
        # Like DELETE ... RETURNING: wait for another holder, then re-check.
        lock = self._lock(key)
        if lock not in self._held:
            await lock.acquire()
            self._held.append(lock)
        present = key in self._visible()
        self._p.cleanup_added.pop(key, None)
        self._p.cleanup_removed.add(key)
        return present

    async def claim_stale(self, before: datetime, limit: int) -> list[str]:
        queued = {**self._s.storage_cleanup, **self._p.cleanup_added}
        stale = sorted(
            (at, key) for key, at in queued.items() if key in self._visible() and at < before
        )
        # Like FOR UPDATE SKIP LOCKED: skip keys another unit of work holds, lock the rest.
        claimed: list[str] = []
        for _, key in stale:
            if len(claimed) == limit:
                break
            lock = self._lock(key)
            if lock not in self._held:
                if lock.locked():
                    continue
                await lock.acquire()
                self._held.append(lock)
            claimed.append(key)
        return claimed


class _SiteSettings:
    def __init__(self, store: InMemoryStore) -> None:
        self._s = store

    async def get(self) -> SiteSettings:
        return self._s.site_settings


class InMemoryUnitOfWork:
    orders: _Orders
    recordings: _Recordings
    jobs: _Jobs
    events: _Events
    storage_cleanup: _StorageCleanup
    site_settings: _SiteSettings

    def __init__(self, store: InMemoryStore, now: Callable[[], datetime]) -> None:
        self._store = store
        self._now = now
        self._pending = _Pending()
        self._held_locks: list[asyncio.Lock] = []

    def _bind(self) -> None:
        self.orders = _Orders(
            self._store, self._pending, lambda ip: self._lock_ip_quota(f"orders:{ip}")
        )
        self.recordings = _Recordings(self._store, self._pending)
        self.jobs = _Jobs(self._store, self._pending)
        self.events = _Events(self._store, self._pending, self._lock_ip_quota)
        self.storage_cleanup = _StorageCleanup(
            self._store, self._pending, self._now, self._held_locks
        )
        self.site_settings = _SiteSettings(self._store)

    async def _lock_ip_quota(self, key: str) -> None:
        lock = self._store.ip_locks.setdefault(key, asyncio.Lock())
        if lock in self._held_locks:
            return
        await lock.acquire()
        self._held_locks.append(lock)

    async def __aenter__(self) -> Self:
        self._pending = _Pending()
        self._bind()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.rollback()

    async def commit(self) -> None:
        p, s = self._pending, self._store
        s.orders.update(p.orders)
        s.recordings.update(p.recordings)
        for key, job in p.jobs.items():
            if key not in s.jobs:
                s.last_job_id += 1
                job.id = s.last_job_id
                s.jobs[key] = job
        s.events.extend(p.events)
        for storage_key in p.cleanup_removed:
            s.storage_cleanup.pop(storage_key, None)
        s.storage_cleanup.update(p.cleanup_added)
        self._release_locks()
        self._pending = _Pending()
        self._bind()

    async def rollback(self) -> None:
        self._release_locks()
        self._pending = _Pending()
        self._bind()

    def _release_locks(self) -> None:
        for lock in self._held_locks:
            lock.release()
        self._held_locks.clear()


class InMemoryUnitOfWorkFactory:
    def __init__(
        self,
        store: InMemoryStore | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store or InMemoryStore()
        # Stamps the cleanup queue, like the column's server default.
        self.now = now or (lambda: datetime.now(UTC))

    def __call__(self) -> InMemoryUnitOfWork:
        return InMemoryUnitOfWork(self.store, self.now)
