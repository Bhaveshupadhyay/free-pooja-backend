"""Order use cases: create, start the sankalp, complete it, dakshina, read status."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from free_pooja.core.security import (
    generate_access_token,
    generate_short_code,
    hash_token,
    tokens_match,
)
from free_pooja.domain.enums import DakshinaChoice, JobStage, OrderMode, RecordingSlot
from free_pooja.domain.errors import (
    CaptchaFailedError,
    DuplicateIdempotencyKeyError,
    RateLimitedError,
    ShortCodeTakenError,
)
from free_pooja.domain.models import DevoteeDetails, Job, Order, OrderEvent, Recording
from free_pooja.domain.ports import (
    CaptchaVerifier,
    Clock,
    Hasher,
    OrderRepository,
    UnitOfWork,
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
    # Non-empty only when a retry returned an order that already has clips.
    recordings: list[Recording] = field(default_factory=list)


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
        self,
        details: DevoteeDetails,
        client: ClientContext,
        captcha_token: str | None,
        idempotency_key: str | None = None,
    ) -> CreatedOrder:
        """Create a draft order.

        With an `idempotency_key`, a retry of a create that already committed (the
        response was lost) returns that same order instead of a second one. The token is
        derived from the key with the server secret, so every response for one key
        carries the same token, whatever order they arrive in. That is no weaker than a
        random token: whoever holds the key could already replay the request to get one.
        Only hashes of the key and the token are stored.
        """
        key_hash = hash_token(idempotency_key) if idempotency_key else None
        token = (
            self._hasher.hash(f"order-access-token:{idempotency_key}")
            if idempotency_key
            else generate_access_token()
        )
        if key_hash is not None:
            async with self._uow_factory() as uow:
                existing = await self._return_existing(uow, key_hash, token)
            if existing is not None:
                return existing

        if not await self._captcha.verify(captcha_token, client.ip):
            raise CaptchaFailedError("Please complete the verification and try again.")

        now = self._clock.now()
        ip_hash = self._hasher.hash(client.ip) if client.ip else None

        try:
            async with self._uow_factory() as uow:
                if ip_hash is not None:
                    # Serialise count-and-insert per IP so concurrent creates can't overshoot.
                    await uow.orders.lock_ip_quota(ip_hash)
                    if key_hash is not None:
                        # A concurrent request with this key may have committed while we
                        # waited for the lock (and used the last slot): return its order.
                        existing = await self._return_existing(uow, key_hash, token)
                        if existing is not None:
                            return existing
                    recent = await uow.orders.count_created_by_ip_since(
                        ip_hash, now - timedelta(hours=1)
                    )
                    if recent >= self._policy.max_orders_per_ip_per_hour:
                        raise RateLimitedError(
                            "Too many pujas from this network. Please try again in an hour.",
                            details={"retry_after_s": 3600},
                        )

                order = await self._insert_with_unique_code(
                    uow.orders,
                    lambda code: Order(
                        id=uuid.uuid4(),
                        short_code=code,
                        access_token_hash=hash_token(token),
                        details=details,
                        asset_version=self._policy.asset_version,
                        ip_hash=ip_hash,
                        session_id=client.session_id,
                        idempotency_key_hash=key_hash,
                        created_at=now,
                        last_activity_at=now,
                    ),
                )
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
        except DuplicateIdempotencyKeyError:
            # A concurrent request with the same key committed first: return that order.
            assert key_hash is not None
            async with self._uow_factory() as uow:
                existing = await self._return_existing(uow, key_hash, token)
            if existing is None:
                raise
            return existing

        logger.info("order created", extra={"order_id": str(order.id)})
        return CreatedOrder(order=order, access_token=token)

    @staticmethod
    async def _return_existing(uow: UnitOfWork, key_hash: str, token: str) -> CreatedOrder | None:
        """Within `uow`: the order created with this key, if any, with its token.

        The token is normally unchanged; it is re-stored only if the server secret it is
        derived from was rotated since the order was created.
        """
        order = await uow.orders.get_by_idempotency_key(key_hash)
        if order is None:
            return None
        if not tokens_match(token, order.access_token_hash):
            order.access_token_hash = hash_token(token)
            await uow.orders.save(order)
        recordings = await uow.recordings.list_for_order(order.id)
        await uow.commit()
        logger.info("order create retried", extra={"order_id": str(order.id)})
        return CreatedOrder(order=order, access_token=token, recordings=recordings)

    async def get_order(self, order_id: uuid.UUID, token: str) -> OrderView:
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token)
            recordings = await uow.recordings.list_for_order(order_id)
        return OrderView(order=order, recordings=recordings)

    async def start_sankalp(
        self, order_id: uuid.UUID, token: str, mode: OrderMode | None
    ) -> OrderView:
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token, for_update=True)
            first_start = order.sankalp_started_at is None
            order.start_sankalp(mode, self._clock.now())
            await uow.orders.save(order)
            if first_start:
                await uow.events.add_many(
                    [
                        OrderEvent(
                            name="sankalp_started",
                            order_id=order.id,
                            detail={"mode": order.mode.value},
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
            changed = order.record_dakshina(choice, paid_claimed, self._clock.now())
            await uow.orders.save(order)
            if changed:  # a retried request records no second event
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
    async def _insert_with_unique_code(
        orders: OrderRepository, build: Callable[[str], Order]
    ) -> Order:
        # 31^6 ≈ 887M codes, so a collision is rare. The unique index decides; on a lost
        # race the insert is retried with a new code inside the same transaction.
        for _ in range(_SHORT_CODE_ATTEMPTS):
            order = build(generate_short_code())
            try:
                await orders.add(order)
            except ShortCodeTakenError:
                continue
            return order
        raise RuntimeError("could not allocate a unique short code")
