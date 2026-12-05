from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from starlette.requests import Request

from free_pooja.api.deps import get_client_ip
from free_pooja.core.config import Environment, Settings, StorageBackend
from free_pooja.core.security import hash_token
from free_pooja.domain.enums import Gender, Intention, PlaceForm, RecordingSlot
from free_pooja.domain.errors import ShortCodeTakenError, StorageError
from free_pooja.domain.models import DevoteeDetails, Order, OrderEvent
from free_pooja.integrations.captcha import TurnstileVerifier
from free_pooja.repositories.memory import InMemoryUnitOfWork, InMemoryUnitOfWorkFactory
from free_pooja.services.orders import OrderService
from free_pooja.services.recordings import RecordingService, UploadPolicy
from free_pooja.services.storage_cleanup import StorageCleanupService
from free_pooja.storage.adapters import (
    InMemoryStorage,
    R2Storage,
    SupabaseStorage,
    sigv4_headers,
)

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


# --- Second review round -----------------------------------------------------------------


def test_cors_entries_must_be_origins() -> None:
    assert _settings(cors_origins="https://Pooja.example/,http://localhost:5173").cors_origins == [
        "https://pooja.example",
        "http://localhost:5173",
    ]
    assert _settings(cors_origins="https://pooja.example:8443").cors_origins == [
        "https://pooja.example:8443"
    ]
    for bad in ("https://pooja.example/app", "https://pooja.example?x=1", "pooja.example"):
        with pytest.raises(ValidationError, match="not an origin"):
            _settings(cors_origins=bad)


async def test_deeply_nested_turnstile_json_fails_closed() -> None:
    body = b"[" * 100_000 + b"]" * 100_000
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as http:
        assert await TurnstileVerifier(http, "secret").verify("token", None) is False


@pytest.mark.parametrize("method", ["put", "delete"])
async def test_supabase_redirect_is_not_success(method: str) -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(307, headers={"location": "https://elsewhere"})
    )
    async with httpx.AsyncClient(transport=transport) as http:
        storage = SupabaseStorage(http, "https://p.supabase.co", "key", "recordings")
        with pytest.raises(StorageError):
            if method == "put":
                await storage.put("k", b"x", "audio/webm")
            else:
                await storage.delete("k")


class _Clock:
    def __init__(self) -> None:
        self.current = NOW

    def now(self) -> datetime:
        return self.current


class _FlakyStorage(InMemoryStorage):
    def __init__(self) -> None:
        super().__init__()
        self.fail_put = False
        self.fail_delete = False

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await super().put(key, data, content_type)  # the bytes land...
        if self.fail_put:
            raise StorageError("timeout")  # ...but the reply is lost

    async def delete(self, key: str) -> None:
        if self.fail_delete:
            raise StorageError("down")
        await super().delete(key)


async def _voice_order(factory: InMemoryUnitOfWorkFactory) -> tuple[uuid.UUID, str]:
    token = "t" * 43
    order = _order()
    order.access_token_hash = hash_token(token)
    order.start_sankalp(None, NOW)
    async with factory() as uow:
        await uow.orders.add(order)
        await uow.commit()
    return order.id, token


def _services(
    storage: InMemoryStorage,
) -> tuple[InMemoryUnitOfWorkFactory, RecordingService, StorageCleanupService, _Clock]:
    clock = _Clock()
    factory = InMemoryUnitOfWorkFactory(now=clock.now)
    policy = UploadPolicy(max_bytes=1000, allowed_mime_types=frozenset({"audio/webm"}))
    return (
        factory,
        RecordingService(factory, storage, clock, policy),
        StorageCleanupService(factory, storage, clock, grace=timedelta(hours=1)),
        clock,
    )


async def test_storage_timeout_leaves_key_queued_and_sweep_deletes_it() -> None:
    storage = _FlakyStorage()
    factory, recordings, sweeper, clock = _services(storage)
    order_id, token = await _voice_order(factory)
    storage.fail_put = True
    storage.fail_delete = True  # and the immediate discard fails too
    with pytest.raises(StorageError):
        await recordings.upload(order_id, token, RecordingSlot.NAME, b"x", "audio/webm", None)
    assert len(storage.objects) == 1
    assert len(factory.store.storage_cleanup) == 1

    storage.fail_delete = False
    assert (await sweeper.sweep()).deleted == 0  # too young: may still be publishing
    clock.current += timedelta(hours=2)
    assert (await sweeper.sweep()).deleted == 1
    assert storage.objects == {}
    assert factory.store.storage_cleanup == {}


async def test_failed_replaced_clip_delete_is_swept_later() -> None:
    storage = _FlakyStorage()
    factory, recordings, sweeper, clock = _services(storage)
    order_id, token = await _voice_order(factory)
    first = await recordings.upload(order_id, token, RecordingSlot.NAME, b"1", "audio/webm", None)
    storage.fail_delete = True
    second = await recordings.upload(order_id, token, RecordingSlot.NAME, b"2", "audio/webm", None)
    assert set(storage.objects) == {first.storage_key, second.storage_key}
    assert set(factory.store.storage_cleanup) == {first.storage_key}

    storage.fail_delete = False
    clock.current += timedelta(hours=2)
    result = await sweeper.sweep()
    assert (result.deleted, result.failed) == (1, 0)
    assert set(storage.objects) == {second.storage_key}


async def test_ambiguous_commit_keeps_the_published_clip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = InMemoryStorage()
    factory, recordings, sweeper, clock = _services(storage)
    order_id, token = await _voice_order(factory)

    real_commit = InMemoryUnitOfWork.commit
    calls = 0

    async def commit_then_lose_reply(self: InMemoryUnitOfWork) -> None:
        nonlocal calls
        calls += 1
        await real_commit(self)
        if calls == 2:  # the publish transaction: applied, but the caller sees an error
            raise ConnectionError("connection lost")

    monkeypatch.setattr(InMemoryUnitOfWork, "commit", commit_then_lose_reply)
    with pytest.raises(ConnectionError):
        await recordings.upload(order_id, token, RecordingSlot.NAME, b"x", "audio/webm", None)
    monkeypatch.undo()

    (recording,) = factory.store.recordings.values()
    assert recording.storage_key in storage.objects  # not deleted
    clock.current += timedelta(hours=2)
    await sweeper.sweep()
    assert recording.storage_key in storage.objects


async def test_publish_fails_cleanly_if_sweeper_took_the_attempt() -> None:
    storage = InMemoryStorage()
    factory, recordings, _, _ = _services(storage)
    order_id, token = await _voice_order(factory)

    class _SweptStorage(InMemoryStorage):
        async def put(self, key: str, data: bytes, content_type: str) -> None:
            await super().put(key, data, content_type)
            async with factory() as uow:  # a sweeper removes the attempt meanwhile
                await uow.storage_cleanup.claim(key)
                await uow.commit()

    swept = _SweptStorage()
    recordings._storage = swept
    with pytest.raises(StorageError, match="too long"):
        await recordings.upload(order_id, token, RecordingSlot.NAME, b"x", "audio/webm", None)
    assert factory.store.recordings == {}
    # The sweeper deleted before the write landed; the late object is removed anyway.
    assert swept.objects == {}


async def test_cleanup_keys_stay_locked_until_the_unit_of_work_ends() -> None:
    clock = _Clock()
    factory = InMemoryUnitOfWorkFactory(now=clock.now)
    async with factory() as uow:
        await uow.storage_cleanup.add("k")
        await uow.commit()
    clock.current += timedelta(hours=2)

    async with factory() as sweeping:
        assert await sweeping.storage_cleanup.claim_stale(clock.now(), 10) == ["k"]
        async with factory() as other:
            # Like SKIP LOCKED: a second sweeper doesn't see the selected key.
            assert await other.storage_cleanup.claim_stale(clock.now(), 10) == []
            await other.rollback()

        async def publish() -> bool:
            async with factory() as uow:
                return await uow.storage_cleanup.claim("k")

        waiting = asyncio.create_task(publish())
        await asyncio.sleep(0)
        assert not waiting.done()  # blocked on the sweeper's lock
        assert await sweeping.storage_cleanup.claim("k")
        await sweeping.commit()
    assert await waiting is False  # re-checked after the lock: already gone


# --- Cloudflare R2 -----------------------------------------------------------------------

_AWS_KEY = "AKIAIOSFODNN7EXAMPLE"
_AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"  # AWS's documented example key


def test_sigv4_matches_aws_documented_examples() -> None:
    get = sigv4_headers(
        method="GET",
        url="https://examplebucket.s3.amazonaws.com/test.txt",
        headers={"Range": "bytes=0-9"},
        payload_sha256=hashlib.sha256(b"").hexdigest(),
        access_key_id=_AWS_KEY,
        secret_access_key=_AWS_SECRET,
        region="us-east-1",
        now=datetime(2013, 5, 24, tzinfo=UTC),
    )
    assert get["Authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )
    put = sigv4_headers(
        method="PUT",
        url="https://examplebucket.s3.amazonaws.com/test%24file.text",
        headers={
            "Date": "Fri, 24 May 2013 00:00:00 GMT",
            "x-amz-storage-class": "REDUCED_REDUNDANCY",
        },
        payload_sha256=hashlib.sha256(b"Welcome to Amazon S3.").hexdigest(),
        access_key_id=_AWS_KEY,
        secret_access_key=_AWS_SECRET,
        region="us-east-1",
        now=datetime(2013, 5, 24, tzinfo=UTC),
    )
    assert put["Authorization"].endswith(
        "Signature=98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"
    )


async def test_r2_put_and_delete_are_signed_s3_requests() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200 if request.method == "PUT" else 204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        storage = R2Storage(
            http, "acct123", "key-id", "secret", "pooja-recordings", clock=lambda: NOW
        )
        await storage.put("orders/1/raw/name-ab.webm", b"opus", "audio/webm")
        await storage.delete("orders/1/raw/name-ab.webm")

    put, delete = seen
    assert put.method == "PUT"
    assert str(put.url) == (
        "https://acct123.r2.cloudflarestorage.com/pooja-recordings/orders/1/raw/name-ab.webm"
    )
    assert put.read() == b"opus"
    assert put.headers["content-type"] == "audio/webm"
    assert put.headers["x-amz-content-sha256"] == hashlib.sha256(b"opus").hexdigest()
    assert put.headers["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=key-id/20261205/auto/s3/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, Signature="
    )
    assert delete.method == "DELETE"


@pytest.mark.parametrize("status", [307, 403, 500])
async def test_r2_non_2xx_is_a_storage_error(status: int) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status))
    async with httpx.AsyncClient(transport=transport) as http:
        storage = R2Storage(http, "acct", "k", "s", "b")
        with pytest.raises(StorageError):
            await storage.put("k", b"x", "audio/webm")
        with pytest.raises(StorageError):
            await storage.delete("k")


def test_r2_backend_requires_credentials() -> None:
    from free_pooja.container import build_storage

    settings = _settings(storage_backend=StorageBackend.R2)
    with pytest.raises(RuntimeError, match="R2_ACCOUNT_ID"):
        build_storage(settings, httpx.AsyncClient())
    configured = _settings(
        storage_backend=StorageBackend.R2,
        r2_account_id="acct",
        r2_access_key_id="k",
        r2_secret_access_key="s",
    )
    assert isinstance(build_storage(configured, httpx.AsyncClient()), R2Storage)


def test_media_base_url_rules() -> None:
    assert _settings(media_base_url="https://media.example.com/").media_base_url == (
        "https://media.example.com"
    )
    with pytest.raises(ValidationError):
        _settings(media_base_url="media.example.com")
    prod = {
        "environment": Environment.PRODUCTION,
        "hash_salt": "x" * 64,
        "cors_origins": "https://pooja.example",
        "storage_backend": StorageBackend.R2,
    }
    assert _settings(**prod, media_base_url="https://media.example.com").is_production
    with pytest.raises(ValidationError, match=r"r2\.dev"):
        _settings(**prod, media_base_url="https://pub-abc.r2.dev")
    for upper in ("HTTP://media.example.com", "https://pub-abc.R2.DEV"):
        with pytest.raises(ValidationError, match="MEDIA_BASE_URL"):
            _settings(**prod, media_base_url=upper)
    assert _settings(media_base_url="HTTPS://Media.Example.com/v1/").media_base_url == (
        "https://media.example.com/v1"
    )
    assert _settings(media_base_url="https://media.example.com:8443/v1").media_base_url == (
        "https://media.example.com:8443/v1"
    )
    for bad in (
        "https://media.example.com/v1#x",
        "https://u:p@media.example.com",
        "https://media.example.com:bad/v1",
        "https://media.example.com:65536/v1",
    ):
        with pytest.raises(ValidationError):
            _settings(media_base_url=bad)


def test_upi_qr_payload_must_be_a_upi_link() -> None:
    link = "upi://pay?pa=shop@paytm&pn=Shop&sign=abc+/="
    assert _settings(upi_qr_payload=f"  {link} ").upi_qr_payload == link
    for bad in (
        "https://pay.example/x",
        "upi://pay?pn=NoPayee",
        "upi://pay?xpa=shop@paytm",
        "upi://pay?pa=",
    ):
        with pytest.raises(ValidationError, match="UPI_QR_PAYLOAD"):
            _settings(upi_qr_payload=bad)
