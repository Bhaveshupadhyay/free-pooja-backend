"""Funnel events from the website (design 0.10)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from free_pooja.domain.errors import RateLimitedError
from free_pooja.domain.models import OrderEvent
from free_pooja.domain.ports import Clock, Hasher, UnitOfWork, UnitOfWorkFactory
from free_pooja.services.access import load_authorized_order

# Client clocks are wrong surprisingly often; clamp event times to a sane window.
_MAX_CLOCK_SKEW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class ClientEvent:
    name: str
    detail: dict[str, Any]
    at: datetime | None = None
    # Set by the website per event; a retried batch with the same ids is stored once.
    id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class EventPolicy:
    # Events not tied to an order need no token, so they are capped per IP and hour.
    max_anonymous_events_per_ip_per_hour: int


class EventService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        hasher: Hasher,
        policy: EventPolicy,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._hasher = hasher
        self._policy = policy

    async def track(
        self,
        events: list[ClientEvent],
        session_id: str | None,
        order_id: uuid.UUID | None = None,
        token: str | None = None,
        client_ip: str | None = None,
    ) -> int:
        now = self._clock.now()
        ip_hash = self._hasher.hash(client_ip) if client_ip else None
        async with self._uow_factory() as uow:
            if order_id is not None:
                # Only the order's owner may attach events to it.
                await load_authorized_order(uow, order_id, token)
            fresh = await self._new_events(uow, events)
            if order_id is None and ip_hash is not None and fresh:
                # Count and insert one batch at a time per IP, and charge only the events
                # this batch actually adds: an exact replay of a stored batch is free.
                await uow.events.lock_ip_quota(ip_hash)
                fresh = await self._new_events(uow, events)
                recent = await uow.events.count_anonymous_by_ip_since(
                    ip_hash, now - timedelta(hours=1)
                )
                if (
                    fresh
                    and recent + len(fresh) > self._policy.max_anonymous_events_per_ip_per_hour
                ):
                    raise RateLimitedError(
                        "Too many events from this network.", details={"retry_after_s": 3600}
                    )
            await uow.events.add_many(
                [
                    OrderEvent(
                        name=e.name,
                        order_id=order_id,
                        session_id=session_id,
                        detail={**e.detail, "source": "web"},
                        at=_clamp(e.at, now),
                        client_event_id=e.id,
                        ip_hash=ip_hash,
                        received_at=now,
                    )
                    for e in fresh
                ]
            )
            await uow.commit()
        return len(events)

    @staticmethod
    async def _new_events(uow: UnitOfWork, events: list[ClientEvent]) -> list[ClientEvent]:
        """The events not stored yet, without duplicates within the batch."""
        ids = [e.id for e in events if e.id is not None]
        stored = await uow.events.existing_client_ids(ids)
        fresh: list[ClientEvent] = []
        for e in events:
            if e.id is not None:
                if e.id in stored:
                    continue
                stored.add(e.id)
            fresh.append(e)
        return fresh


def _clamp(at: datetime | None, now: datetime) -> datetime:
    if at is None:
        return now
    if at.tzinfo is None:  # the API rejects these; other callers get UTC assumed
        at = at.replace(tzinfo=UTC)
    return at if abs(at - now) <= _MAX_CLOCK_SKEW else now
