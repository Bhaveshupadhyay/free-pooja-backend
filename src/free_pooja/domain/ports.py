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
from free_pooja.domain.models import Job, Order, OrderEvent, Recording

# --- Persistence ------------------------------------------------------------------------------


class OrderRepository(Protocol):
    async def add(self, order: Order) -> None: ...
    async def get(self, order_id: uuid.UUID) -> Order | None: ...
    async def get_for_update(self, order_id: uuid.UUID) -> Order | None: ...
    async def save(self, order: Order) -> None: ...
    async def short_code_exists(self, short_code: str) -> bool: ...
    async def count_created_by_ip_since(self, ip_hash: str, since: datetime) -> int: ...


class RecordingRepository(Protocol):
    async def upsert(self, recording: Recording) -> None: ...
    async def list_for_order(self, order_id: uuid.UUID) -> list[Recording]: ...


class JobQueue(Protocol):
    """Postgres-as-queue (design 5). `enqueue` joins the caller's transaction."""

    async def enqueue(self, job: Job) -> None: ...
    async def get(self, order_id: uuid.UUID, stage: JobStage) -> Job | None: ...


class EventRepository(Protocol):
    async def add_many(self, events: list[OrderEvent]) -> None: ...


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
    "UnitOfWork",
    "UnitOfWorkFactory",
]
