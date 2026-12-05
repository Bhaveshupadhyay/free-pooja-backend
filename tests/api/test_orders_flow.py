from __future__ import annotations

import httpx

from free_pooja.container import Container
from free_pooja.domain.enums import JobStage
from free_pooja.repositories.memory import InMemoryUnitOfWorkFactory
from free_pooja.storage.adapters import InMemoryStorage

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
    assert f"orders/{order_id}/raw/name.webm" in storage.objects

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
    client: httpx.AsyncClient, order_payload: dict[str, object]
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
            "events": [{"name": "landing"}, {"name": "mic_allowed"}],
        },
    )
    assert res.status_code == 202
    assert res.json() == {"accepted": 2}

    # Attaching events to an order requires its token.
    res = await client.post(
        f"{API}/events",
        json={
            "session_id": "sess_12345678",
            "order_id": order_id,
            "events": [{"name": "wa_opened"}],
        },
    )
    assert res.status_code == 404


async def test_public_config_and_health(client: httpx.AsyncClient) -> None:
    res = await client.get(f"{API}/config")
    assert res.json()["whatsapp_number"] == "919999999999"
    assert res.json()["dakshina_amounts"] == [21, 51, 101, 251]
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    res = await client.get("/readyz")
    assert res.status_code == 200
    assert res.headers["x-request-id"]
