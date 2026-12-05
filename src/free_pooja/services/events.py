"""Funnel events from the website (design 0.10)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from free_pooja.domain.models import OrderEvent
from free_pooja.domain.ports import Clock, UnitOfWorkFactory
from free_pooja.services.access import load_authorized_order

# Client clocks are wrong surprisingly often; clamp event times to a sane window.
_MAX_CLOCK_SKEW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class ClientEvent:
    name: str
    detail: dict[str, Any]
    at: datetime | None = None


class EventService:
    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock) -> None:
        self._uow_factory = uow_factory
        self._clock = clock

    async def track(
        self,
        events: list[ClientEvent],
        session_id: str | None,
        order_id: uuid.UUID | None = None,
        token: str | None = None,
    ) -> int:
        now = self._clock.now()
        async with self._uow_factory() as uow:
            if order_id is not None:
                # Only the order's owner may attach events to it.
                await load_authorized_order(uow, order_id, token)
            await uow.events.add_many(
                [
                    OrderEvent(
                        name=e.name,
                        order_id=order_id,
                        session_id=session_id,
                        detail={**e.detail, "source": "web"},
                        at=e.at if e.at and abs(e.at - now) <= _MAX_CLOCK_SKEW else now,
                    )
                    for e in events
                ]
            )
            await uow.commit()
        return len(events)
