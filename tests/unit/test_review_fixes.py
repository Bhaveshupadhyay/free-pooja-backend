from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request

from free_pooja.api.deps import get_client_ip
from free_pooja.core.config import Environment, Settings, StorageBackend
from free_pooja.domain.enums import Gender, Intention, PlaceForm
from free_pooja.domain.errors import ShortCodeTakenError
from free_pooja.domain.models import DevoteeDetails, Order, OrderEvent
from free_pooja.integrations.captcha import TurnstileVerifier
from free_pooja.repositories.memory import InMemoryUnitOfWorkFactory
from free_pooja.services.orders import OrderService
from free_pooja.storage.adapters import SupabaseStorage

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


def _settings(**kwargs: Any) -> Settings:
    return Settings(_env_file=None, **kwargs)


def _order(code: str = "ABCDEF") -> Order:
    return Order(
        id=uuid.uuid4(),
        short_code=code,
        access_token_hash="h",
        details=DevoteeDetails(
            gender=Gender.MALE, place_form=PlaceForm.NAGARE, intention=Intention.SHANTI
        ),
        created_at=NOW,
    )


# --- Settings ----------------------------------------------------------------------------


def test_unknown_dakshina_amount_fails_at_startup() -> None:
    with pytest.raises(ValidationError, match="DakshinaChoice"):
        _settings(dakshina_amounts="21,31")
    assert _settings(dakshina_amounts="21,51").dakshina_amounts == [21, 51]


def test_production_requires_real_secrets_cors_and_shared_storage() -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(environment=Environment.PRODUCTION)
    message = str(exc.value)
    assert "HASH_SALT" in message
    assert "CORS_ORIGINS" in message
    assert "STORAGE_BACKEND" in message

    ok = _settings(
        environment=Environment.PRODUCTION,
        hash_salt="x" * 64,
        cors_origins="https://pooja.example",
        storage_backend=StorageBackend.SUPABASE,
    )
    assert ok.is_production


# --- Client IP ---------------------------------------------------------------------------


def _request(peer: str, headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "client": (peer, 1234),
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        }
    )


def test_forwarded_header_ignored_from_untrusted_peer() -> None:
    settings = _settings(client_ip_header="x-forwarded-for", trusted_proxies="10.0.0.0/8")
    req = _request("203.0.113.9", {"X-Forwarded-For": "1.2.3.4"})
    assert get_client_ip(req, settings) == "203.0.113.9"


def test_forwarded_header_used_from_trusted_proxy_rightmost_untrusted_hop() -> None:
    settings = _settings(client_ip_header="x-forwarded-for", trusted_proxies="10.0.0.0/8")
    # The caller forged 1.2.3.4; our proxy appended the real address 198.51.100.7.
    req = _request("10.1.2.3", {"X-Forwarded-For": "1.2.3.4, 198.51.100.7"})
    assert get_client_ip(req, settings) == "198.51.100.7"


def test_no_header_configured_uses_peer() -> None:
    req = _request("203.0.113.9", {"X-Forwarded-For": "1.2.3.4"})
    assert get_client_ip(req, _settings()) == "203.0.113.9"


# --- In-memory unit of work --------------------------------------------------------------


async def test_rollback_does_not_erase_other_units_commits() -> None:
    factory = InMemoryUnitOfWorkFactory()
    first = _order("AAAAAA")
    second = _order("BBBBBB")
    async with factory() as outer:
        await outer.orders.add(first)
        async with factory() as inner:
            await inner.orders.add(second)
            await inner.commit()
        # outer exits without committing: only its own write is discarded
    assert set(factory.store.orders) == {second.id}


async def test_short_code_collision_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = InMemoryUnitOfWorkFactory()
    async with factory() as uow:
        await uow.orders.add(_order("TAKEN1"))
        await uow.commit()

    codes = iter(["TAKEN1", "FRESH2"])
    monkeypatch.setattr("free_pooja.services.orders.generate_short_code", lambda: next(codes))
    async with factory() as uow:
        order = await OrderService._insert_with_unique_code(uow.orders, _order)
        await uow.commit()
    assert order.short_code == "FRESH2"

    async with factory() as uow:
        with pytest.raises(ShortCodeTakenError):
            await uow.orders.add(_order("FRESH2"))


async def test_events_with_same_client_id_are_stored_once() -> None:
    factory = InMemoryUnitOfWorkFactory()
    event_id = uuid.uuid4()
    for _ in range(2):
        async with factory() as uow:
            await uow.events.add_many([OrderEvent(name="landing", client_event_id=event_id)])
            await uow.commit()
    assert len(factory.store.events) == 1


# --- Integrations ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [b"[]", b"not json", b'{"success": "yes"}', b"{}"],
)
async def test_malformed_turnstile_response_fails_closed(body: bytes) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as http:
        assert await TurnstileVerifier(http, "secret").verify("token", None) is False


async def test_supabase_delete_uses_bucket_endpoint_with_prefixes() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        storage = SupabaseStorage(http, "https://p.supabase.co", "key", "recordings")
        await storage.delete("orders/1/raw/name-ab.webm")
    (req,) = seen
    assert req.method == "DELETE"
    assert str(req.url) == "https://p.supabase.co/storage/v1/object/recordings"
    assert req.read() == b'{"prefixes":["orders/1/raw/name-ab.webm"]}'
