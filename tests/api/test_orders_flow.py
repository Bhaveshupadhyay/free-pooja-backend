from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from free_pooja.container import Container
from free_pooja.core.config import Settings
from free_pooja.domain.enums import JobStage
from free_pooja.domain.models import SiteSettings
from free_pooja.main import create_app
from free_pooja.repositories.memory import InMemoryUnitOfWorkFactory
from free_pooja.services.orders import OrderService
from free_pooja.storage.adapters import InMemoryStorage
from tests.conftest import FakeClock

API = "/api/v1"


async def _create(
    client: httpx.AsyncClient, payload: dict[str, object]
) -> tuple[str, dict[str, str]]:
    res = await client.post(f"{API}/orders", json=payload)
    assert res.status_code == 201, res.text
    body = res.json()
    return body["id"], {"X-Order-Token": body["access_token"]}


async def _upload(
    client: httpx.AsyncClient, order_id: str, headers: dict[str, str], slot: str
) -> httpx.Response:
    return await client.put(
        f"{API}/orders/{order_id}/recordings/{slot}",
        headers=headers,
        files={"file": (f"{slot}.webm", b"\x1aE\xdf\xa3fake-opus", "audio/webm;codecs=opus")},
        data={"duration_s": "2.5"},
    )


async def test_full_voice_flow_confirms_and_queues_assembly(
    client: httpx.AsyncClient,
    order_payload: dict[str, object],
    container: Container,
    storage: InMemoryStorage,
) -> None:
    order_id, headers = await _create(client, order_payload)

    res = await client.post(
        f"{API}/orders/{order_id}/start", headers=headers, json={"mode": "voice"}
    )
    assert res.status_code == 200
    assert res.json()["status"] == "recording"
    assert set(res.json()["required_slots"]) == {"city", "gotra", "parent", "name", "family"}

    # Completing early names the missing slots.
    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.status_code == 409
    assert res.json()["error"]["details"]["missing_slots"] == [
        "city",
        "family",
        "gotra",
        "name",
        "parent",
    ]

    for slot in ["repeat_1", "city", "gotra", "parent", "name", "family"]:
        res = await _upload(client, order_id, headers, slot)
        assert res.status_code == 200, res.text
    name_keys = [k for k in storage.objects if k.startswith(f"orders/{order_id}/raw/name-")]
    assert len(name_keys) == 1 and name_keys[0].endswith(".webm")

    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.status_code == 200
    assert res.json()["status"] == "confirmed"

    # Idempotent: a double tap changes nothing and doesn't queue twice.
    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.status_code == 200

    uow_factory = container.uow_factory
    assert isinstance(uow_factory, InMemoryUnitOfWorkFactory)
    jobs = list(uow_factory.store.jobs.values())
    assert [(j.stage, str(j.order_id)) for j in jobs] == [(JobStage.ASSEMBLE, order_id)]

    # After confirmation, recordings are frozen.
    res = await _upload(client, order_id, headers, "name")
    assert res.status_code == 409


async def test_read_along_needs_no_recordings(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, headers = await _create(client, order_payload)
    await client.post(
        f"{API}/orders/{order_id}/start", headers=headers, json={"mode": "read_along"}
    )
    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.status_code == 200
    assert res.json()["status"] == "confirmed"
    assert res.json()["required_slots"] == []


async def test_family_slot_only_required_when_family_given(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, headers = await _create(client, {**order_payload, "has_family": False})
    res = await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    assert "family" not in res.json()["required_slots"]
    assert res.json()["has_family"] is False


async def test_wrong_token_looks_like_missing_order(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, _ = await _create(client, order_payload)
    res = await client.get(f"{API}/orders/{order_id}", headers={"X-Order-Token": "x" * 43})
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "not_found"


async def test_form_takes_no_typed_personal_details(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    res = await client.post(f"{API}/orders", json={**order_payload, "name": "Rohan Sharma"})
    assert res.status_code == 422
    assert "Rohan" not in res.text


async def test_rate_limit_per_ip(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    for _ in range(3):
        assert (await client.post(f"{API}/orders", json=order_payload)).status_code == 201
    res = await client.post(f"{API}/orders", json=order_payload)
    assert res.status_code == 429
    assert res.headers["Retry-After"] == "3600"


async def test_upload_validation(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, headers = await _create(client, order_payload)
    await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    res = await client.put(
        f"{API}/orders/{order_id}/recordings/name",
        headers=headers,
        files={"file": ("x.exe", b"MZ", "application/octet-stream")},
    )
    assert res.status_code == 415
    res = await client.put(
        f"{API}/orders/{order_id}/recordings/not_a_slot",
        headers=headers,
        files={"file": ("x.webm", b"abc", "audio/webm")},
    )
    assert res.status_code == 422


async def test_dakshina_and_events(
    client: httpx.AsyncClient, order_payload: dict[str, object], container: Container
) -> None:
    order_id, headers = await _create(client, order_payload)
    res = await client.post(
        f"{API}/orders/{order_id}/dakshina",
        headers=headers,
        json={"choice": "51", "paid_claimed": True},
    )
    assert res.json() == {"choice": "51", "paid_claimed": True}

    res = await client.post(
        f"{API}/events",
        json={
            "session_id": "sess_12345678",
            "events": [
                {"name": "landing", "id": str(uuid.uuid4())},
                {"name": "mic_allowed", "id": str(uuid.uuid4())},
            ],
        },
    )
    assert res.status_code == 202
    assert res.json() == {"accepted": 2}
    uow_factory = container.uow_factory
    assert isinstance(uow_factory, InMemoryUnitOfWorkFactory)
    stored = [
        (e.name, e.detail, e.session_id) for e in uow_factory.store.events if e.order_id is None
    ]
    assert stored == [
        ("landing", {"source": "web"}, "sess_12345678"),
        ("mic_allowed", {"source": "web"}, "sess_12345678"),
    ]

    # Attaching events to an order requires its token.
    res = await client.post(
        f"{API}/events",
        json={
            "session_id": "sess_12345678",
            "order_id": order_id,
            "events": [{"name": "wa_opened", "id": str(uuid.uuid4())}],
        },
    )
    assert res.status_code == 404


async def test_public_config_and_health(client: httpx.AsyncClient) -> None:
    res = await client.get(f"{API}/config")
    assert res.json()["whatsapp_number"] == "919999999999"
    assert res.json()["dakshina_amounts"] == [21, 51, 101, 251]
    assert res.json()["media_base_url"] is None
    assert res.json()["upi"]["qr_payload"] is None
    assert res.json()["upi"]["payee_address"] == "gauseva@upi"
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    res = await client.get("/readyz")
    assert res.status_code == 200
    assert res.headers["x-request-id"]


async def test_public_config_takes_the_payee_from_site_settings(
    client: httpx.AsyncClient, container: Container, clock: FakeClock
) -> None:
    assert isinstance(container.uow_factory, InMemoryUnitOfWorkFactory)
    container.uow_factory.store.site_settings = SiteSettings(
        upi_payee_address="me@okaxis", upi_payee_name="Gau Seva Trust"
    )
    clock.advance(seconds=31)  # past the cache of an earlier read, if any
    upi = (await client.get(f"{API}/config")).json()["upi"]
    assert upi == {"payee_address": "me@okaxis", "payee_name": "Gau Seva Trust", "qr_payload": None}


async def test_rerecording_replaces_clip_and_cleans_up_old_one(
    client: httpx.AsyncClient,
    order_payload: dict[str, object],
    container: Container,
    storage: InMemoryStorage,
) -> None:
    order_id, headers = await _create(client, order_payload)
    await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    for content in (b"first-take", b"second-take"):
        res = await client.put(
            f"{API}/orders/{order_id}/recordings/name",
            headers=headers,
            files={"file": ("n.webm", content, "audio/webm")},
        )
        assert res.status_code == 200, res.text

    uow_factory = container.uow_factory
    assert isinstance(uow_factory, InMemoryUnitOfWorkFactory)
    (recording,) = [r for r in uow_factory.store.recordings.values() if r.slot.value == "name"]
    # The row points at the second take, the first object is gone, nothing is left queued.
    assert storage.objects[recording.storage_key][0] == b"second-take"
    assert [k for k in storage.objects if "/raw/name-" in k] == [recording.storage_key]
    assert uow_factory.store.storage_cleanup == {}


async def test_rejected_upload_keeps_committed_clip(
    client: httpx.AsyncClient,
    order_payload: dict[str, object],
    container: Container,
    storage: InMemoryStorage,
) -> None:
    order_id, headers = await _create(client, {**order_payload, "has_family": False})
    await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    for slot in ["city", "gotra", "parent", "name"]:
        assert (await _upload(client, order_id, headers, slot)).status_code == 200
    before = dict(storage.objects)
    assert (await client.post(f"{API}/orders/{order_id}/complete", headers=headers)).is_success

    res = await _upload(client, order_id, headers, "name")
    assert res.status_code == 409
    assert storage.objects == before


async def test_resume_keeps_mode_and_rejects_switch(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, headers = await _create(client, order_payload)
    res = await client.post(
        f"{API}/orders/{order_id}/start", headers=headers, json={"mode": "read_along"}
    )
    assert res.json()["mode"] == "read_along"
    res = await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    assert res.status_code == 200
    assert res.json()["mode"] == "read_along"
    res = await client.post(
        f"{API}/orders/{order_id}/start", headers=headers, json={"mode": "voice"}
    )
    assert res.status_code == 409


async def test_short_token_gets_404_not_422(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    order_id, _ = await _create(client, order_payload)
    res = await client.get(f"{API}/orders/{order_id}", headers={"X-Order-Token": "short"})
    assert res.status_code == 404


async def test_idempotent_create_returns_same_order(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    key = {"Idempotency-Key": "submit_0123456789abcdef"}
    first = await client.post(f"{API}/orders", json=order_payload, headers=key)
    retry = await client.post(f"{API}/orders", json=order_payload, headers=key)
    assert first.status_code == retry.status_code == 201
    assert first.json()["id"] == retry.json()["id"]
    order_id = retry.json()["id"]
    # Both responses carry the same token, so whichever arrives last still works.
    assert first.json()["access_token"] == retry.json()["access_token"]
    headers = {"X-Order-Token": first.json()["access_token"]}
    assert (await client.get(f"{API}/orders/{order_id}", headers=headers)).status_code == 200

    # Another key gets another token.
    other = await client.post(
        f"{API}/orders", json=order_payload, headers={"Idempotency-Key": "submit_fedcba9876543210"}
    )
    assert other.json()["access_token"] != first.json()["access_token"]


async def test_retried_event_batch_is_stored_once(
    client: httpx.AsyncClient, container: Container
) -> None:
    body = {
        "session_id": "sess_12345678",
        "events": [
            {"name": "landing", "id": "6f1c2a4e-9b1d-4c33-9a59-0d6a3d4f8e21"},
            {"name": "mic_allowed", "id": "0b5e8d0a-3c3f-4a51-8a0e-5d4b0d1b7c11"},
        ],
    }
    for _ in range(2):
        assert (await client.post(f"{API}/events", json=body)).status_code == 202
    uow_factory = container.uow_factory
    assert isinstance(uow_factory, InMemoryUnitOfWorkFactory)
    assert [e.name for e in uow_factory.store.events] == ["landing", "mic_allowed"]


def _event(name: str, **extra: object) -> dict[str, object]:
    return {"name": name, "id": str(uuid.uuid4()), **extra}


async def test_naive_event_timestamp_is_rejected(client: httpx.AsyncClient) -> None:
    body: dict[str, object] = {
        "session_id": "sess_12345678",
        "events": [_event("landing", at="2026-12-05T12:00:00")],
    }
    assert (await client.post(f"{API}/events", json=body)).status_code == 422
    body["events"] = [_event("landing", at="2026-12-05T12:00:00+05:30")]
    assert (await client.post(f"{API}/events", json=body)).status_code == 202


async def test_event_without_id_is_rejected(client: httpx.AsyncClient) -> None:
    body = {"session_id": "sess_12345678", "events": [{"name": "landing"}]}
    assert (await client.post(f"{API}/events", json=body)).status_code == 422


async def test_anonymous_events_are_capped_per_ip(
    settings: Settings, container: Container, clock: FakeClock
) -> None:
    capped = settings.model_copy(update={"max_anonymous_events_per_ip_per_hour": 3})
    container.settings = capped
    app = create_app(capped, container_factory=lambda _: container)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            full = {"session_id": "sess_12345678", "events": [_event("a") for _ in range(3)]}
            assert (await c.post(f"{API}/events", json=full)).status_code == 202
            # An exact replay of a stored batch adds nothing, so it isn't charged.
            assert (await c.post(f"{API}/events", json=full)).status_code == 202
            more = {"session_id": "sess_12345678", "events": [_event("b")]}
            assert (await c.post(f"{API}/events", json=more)).status_code == 429
            # The window is an hour of server receive time.
            clock.advance(minutes=61)
            assert (await c.post(f"{API}/events", json=more)).status_code == 202


async def test_idempotent_retry_reports_uploaded_slots(
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    key = {"Idempotency-Key": "submit_0123456789abcdef"}
    first = await client.post(f"{API}/orders", json=order_payload, headers=key)
    order_id = first.json()["id"]
    headers = {"X-Order-Token": first.json()["access_token"]}
    await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    assert (await _upload(client, order_id, headers, "name")).status_code == 200

    retry = await client.post(f"{API}/orders", json=order_payload, headers=key)
    assert retry.json()["uploaded_slots"] == ["name"]
    assert "name" not in retry.json()["missing_slots"]


async def test_oversized_body_is_refused_before_parsing(
    client: httpx.AsyncClient, order_payload: dict[str, object], settings: Settings
) -> None:
    order_id, headers = await _create(client, order_payload)
    big = b"x" * (settings.max_upload_bytes + 128 * 1024)
    res = await client.put(
        f"{API}/orders/{order_id}/recordings/name",
        headers=headers,
        files={"file": ("n.webm", big, "audio/webm")},
    )
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "payload_too_large"


async def test_streamed_oversized_body_is_refused(
    client: httpx.AsyncClient, order_payload: dict[str, object], settings: Settings
) -> None:
    order_id, headers = await _create(client, order_payload)
    chunk = b"x" * 65536
    count = settings.max_upload_bytes // len(chunk) + 4

    async def body() -> AsyncIterator[bytes]:
        # Chunked (no Content-Length): only the byte count can stop it.
        yield (
            b"--xyz\r\n"
            b'Content-Disposition: form-data; name="file"; filename="n.webm"\r\n'
            b"Content-Type: audio/webm\r\n\r\n"
        )
        for _ in range(count):
            yield chunk
        yield b"\r\n--xyz--\r\n"

    res = await client.put(
        f"{API}/orders/{order_id}/recordings/name",
        headers={**headers, "Content-Type": "multipart/form-data; boundary=xyz"},
        content=body(),
    )
    assert res.status_code == 413


async def test_unhandled_error_has_cors_and_request_id(
    client: httpx.AsyncClient,
    container: Container,
    order_payload: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def boom(*_: object, **__: object) -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(OrderService, "create_order", boom)
    res = await client.post(
        f"{API}/orders",
        json=order_payload,
        headers={"Origin": "http://localhost:5173", "X-Request-ID": "req-123"},
    )
    assert res.status_code == 500
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert res.headers["x-request-id"] == "req-123"
    assert res.json()["error"]["request_id"] == "req-123"
