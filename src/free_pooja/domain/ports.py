"""Ports: the interfaces the services depend on.

Services only see these Protocols. Concrete adapters (SQLAlchemy, Supabase Storage,
Cloudflare Turnstile, in-memory fakes for tests) are chosen in `free_pooja.container`,
so any of them can be swapped without touching business code.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from free_pooja.domain.enums import JobStage
from free_pooja.domain.models import Job, Order, OrderEvent, Recording, SiteSettings

# --- Persistence ------------------------------------------------------------------------------


class OrderRepository(Protocol):
    async def add(self, order: Order) -> None:
        """Insert. Raises ShortCodeTakenError / DuplicateIdempotencyKeyError on a unique
        violation, leaving the transaction usable so the caller can retry."""
        ...

    async def lock_ip_quota(self, ip_hash: str) -> None:
        """Serialise the per-IP count-and-insert until the transaction ends."""
        ...

    async def get_by_idempotency_key(self, key_hash: str) -> Order | None: ...
    async def get(self, order_id: uuid.UUID) -> Order | None: ...
    async def get_for_update(self, order_id: uuid.UUID) -> Order | None: ...
    async def save(self, order: Order) -> None: ...
    async def count_created_by_ip_since(self, ip_hash: str, since: datetime) -> int: ...


class RecordingRepository(Protocol):
    async def upsert(self, recording: Recording) -> None: ...
    async def list_for_order(self, order_id: uuid.UUID) -> list[Recording]: ...
    async def key_in_use(self, storage_key: str) -> bool: ...


class JobQueue(Protocol):
    """Postgres-as-queue (design 5). `enqueue` joins the caller's transaction."""

    async def enqueue(self, job: Job) -> None: ...
    async def get(self, order_id: uuid.UUID, stage: JobStage) -> Job | None: ...


class EventRepository(Protocol):
    async def add_many(self, events: list[OrderEvent]) -> None:
        """Append. Events whose client_event_id is already stored are skipped."""
        ...

    async def count_anonymous_by_ip_since(self, ip_hash: str, since: datetime) -> int: ...

    async def existing_client_ids(self, ids: list[uuid.UUID]) -> set[uuid.UUID]: ...

    async def lock_ip_quota(self, ip_hash: str) -> None:
        """Serialise the per-IP anonymous-event count-and-insert until the transaction ends."""
        ...


class StorageCleanupQueue(Protocol):
    """Object keys that no recording may point to: delete them from storage.

    Two kinds of key are queued, each in a committed transaction:
    * an upload attempt, *before* its bytes are written; publishing the recording
      claims (removes) it in the same transaction that points the row at it;
    * a replaced clip, in the transaction that drops the reference to it.
    So any object that might exist without a referencing row is always listed here, and
    `StorageCleanupService.sweep` deletes what is left once it is old enough.
    """

    async def add(self, key: str) -> None: ...

    async def claim(self, key: str) -> bool:
        """Remove the key, waiting for a sweeper that holds it; False if already gone."""
        ...

    async def claim_stale(self, before: datetime, limit: int) -> list[str]:
        """Lock up to `limit` keys queued before `before`, skipping ones locked elsewhere."""
        ...


class SiteSettingsRepository(Protocol):
    async def get(self) -> SiteSettings:
        """The site_settings row; every field None when there is no row."""
        ...


class UnitOfWork(Protocol):
    """One database transaction. Everything written through it commits or rolls back together."""

    @property
    def orders(self) -> OrderRepository: ...
    @property
    def recordings(self) -> RecordingRepository: ...
    @property
    def jobs(self) -> JobQueue: ...
    @property
    def events(self) -> EventRepository: ...
    @property
    def storage_cleanup(self) -> StorageCleanupQueue: ...
    @property
    def site_settings(self) -> SiteSettingsRepository: ...

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...
    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...


class UnitOfWorkFactory(Protocol):
    def __call__(self) -> UnitOfWork: ...


# --- Infrastructure ---------------------------------------------------------------------------


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def delete(self, key: str) -> None: ...


class CaptchaVerifier(Protocol):
    async def verify(self, token: str | None, remote_ip: str | None) -> bool: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class Hasher(Protocol):
    """Keyed hashing for identifiers we must count but must not store in clear (IPs, phones)."""

    def hash(self, value: str) -> str: ...


__all__ = [
    "CaptchaVerifier",
    "Clock",
    "EventRepository",
    "Hasher",
    "JobQueue",
    "ObjectStorage",
    "OrderRepository",
    "RecordingRepository",
    "SiteSettingsRepository",
    "StorageCleanupQueue",
    "UnitOfWork",
    "UnitOfWorkFactory",
]
