"""Order access control: the browser proves ownership with the token it got at creation."""

from __future__ import annotations

import uuid

from free_pooja.core.security import tokens_match
from free_pooja.domain.errors import NotFoundError
from free_pooja.domain.models import Order
from free_pooja.domain.ports import UnitOfWork


async def load_authorized_order(
    uow: UnitOfWork, order_id: uuid.UUID, token: str | None, *, for_update: bool = False
) -> Order:
    order = await (uow.orders.get_for_update(order_id) if for_update else uow.orders.get(order_id))
    # Same answer for "no such order" and "wrong token", so ids can't be probed.
    if order is None or not token or not tokens_match(token, order.access_token_hash):
        raise NotFoundError("Order not found.")
    return order
