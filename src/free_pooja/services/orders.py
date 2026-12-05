"""Order use cases: create, start the sankalp, complete it, dakshina, read status."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta

from free_pooja.core.security import generate_access_token, generate_short_code, hash_token
from free_pooja.domain.enums import DakshinaChoice, JobStage, OrderMode, RecordingSlot
from free_pooja.domain.errors import CaptchaFailedError, RateLimitedError
from free_pooja.domain.models import DevoteeDetails, Job, Order, OrderEvent, Recording
from free_pooja.domain.ports import (
    CaptchaVerifier,
    Clock,
    Hasher,
    OrderRepository,
    UnitOfWorkFactory,
)
from free_pooja.services.access import load_authorized_order

logger = logging.getLogger(__name__)

_SHORT_CODE_ATTEMPTS = 8


@dataclass(frozen=True, slots=True)
class ClientContext:
    ip: str | None
    session_id: str | None = None


@dataclass(frozen=True, slots=True)
class OrderPolicy:
    max_orders_per_ip_per_hour: int
    asset_version: int


@dataclass(frozen=True, slots=True)
class CreatedOrder:
    order: Order
    access_token: str  # returned once; only its hash is stored


@dataclass(frozen=True, slots=True)
class OrderView:
    order: Order
    recordings: list[Recording]

    @property
    def uploaded_slots(self) -> set[RecordingSlot]:
        return {r.slot for r in self.recordings}

    @property
    def missing_slots(self) -> set[RecordingSlot]:
        return set(self.order.required_slots()) - self.uploaded_slots


class OrderService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        captcha: CaptchaVerifier,
        hasher: Hasher,
        clock: Clock,
        policy: OrderPolicy,
    ) -> None:
        self._uow_factory = uow_factory
        self._captcha = captcha
        self._hasher = hasher
        self._clock = clock
        self._policy = policy

    async def create_order(
        self, details: DevoteeDetails, client: ClientContext, captcha_token: str | None
    ) -> CreatedOrder:
        if not await self._captcha.verify(captcha_token, client.ip):
            raise CaptchaFailedError("Please complete the verification and try again.")

        now = self._clock.now()
        ip_hash = self._hasher.hash(client.ip) if client.ip else None
        token = generate_access_token()

        async with self._uow_factory() as uow:
            if ip_hash is not None:
                recent = await uow.orders.count_created_by_ip_since(
                    ip_hash, now - timedelta(hours=1)
                )
                if recent >= self._policy.max_orders_per_ip_per_hour:
                    raise RateLimitedError(
                        "Too many pujas from this network. Please try again in an hour.",
                        details={"retry_after_s": 3600},
                    )

            order = Order(
                id=uuid.uuid4(),
                short_code=await self._unique_short_code(uow.orders),
                access_token_hash=hash_token(token),
                details=details,
                asset_version=self._policy.asset_version,
                ip_hash=ip_hash,
                session_id=client.session_id,
                created_at=now,
                last_activity_at=now,
            )
            await uow.orders.add(order)
            await uow.events.add_many(
                [
                    OrderEvent(
                        name="order_created",
                        order_id=order.id,
                        session_id=client.session_id,
                        detail={
                            "intention": details.intention.value,
                            "has_family": details.has_family,
                        },
                    )
                ]
            )
            await uow.commit()

        logger.info("order created", extra={"order_id": str(order.id)})
        return CreatedOrder(order=order, access_token=token)

    async def get_order(self, order_id: uuid.UUID, token: str) -> OrderView:
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token)
            recordings = await uow.recordings.list_for_order(order_id)
        return OrderView(order=order, recordings=recordings)

    async def start_sankalp(self, order_id: uuid.UUID, token: str, mode: OrderMode) -> OrderView:
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token, for_update=True)
            first_start = order.sankalp_started_at is None
            order.start_sankalp(mode, self._clock.now())
            await uow.orders.save(order)
            if first_start:
                await uow.events.add_many(
                    [
                        OrderEvent(
                            name="sankalp_started", order_id=order.id, detail={"mode": mode.value}
                        )
                    ]
                )
            await uow.commit()
            recordings = await uow.recordings.list_for_order(order_id)
        return OrderView(order=order, recordings=recordings)

    async def complete_sankalp(self, order_id: uuid.UUID, token: str) -> OrderView:
        """Confirm the order and queue it for assembly, in one transaction (design 4.2 step 3).

        A confirmed order therefore can never exist without its job. Safe to call twice.
        """
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token, for_update=True)
            recordings = await uow.recordings.list_for_order(order_id)
            changed = order.confirm({r.slot for r in recordings}, self._clock.now())
            if changed:
                await uow.orders.save(order)
                await uow.jobs.enqueue(Job(order_id=order.id, stage=JobStage.ASSEMBLE))
                await uow.events.add_many(
                    [
                        OrderEvent(
                            name="order_confirmed",
                            order_id=order.id,
                            detail={"mode": order.mode.value, "slots": len(recordings)},
                        )
                    ]
                )
                await uow.commit()
        return OrderView(order=order, recordings=recordings)

    async def record_dakshina(
        self, order_id: uuid.UUID, token: str, choice: DakshinaChoice, paid_claimed: bool
    ) -> Order:
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token, for_update=True)
            order.record_dakshina(choice, paid_claimed, self._clock.now())
            await uow.orders.save(order)
            await uow.events.add_many(
                [
                    OrderEvent(
                        name="dakshina_paid_claimed" if paid_claimed else "dakshina_tapped",
                        order_id=order.id,
                        detail={"choice": choice.value},
                    )
                ]
            )
            await uow.commit()
        return order

    @staticmethod
    async def _unique_short_code(orders: OrderRepository) -> str:
        # 31^6 ≈ 887M codes; a collision is rare and the unique index is the final guard.
        for _ in range(_SHORT_CODE_ATTEMPTS):
            code = generate_short_code()
            if not await orders.short_code_exists(code):
                return code
        raise RuntimeError("could not allocate a unique short code")
