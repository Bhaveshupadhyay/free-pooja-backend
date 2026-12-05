"""End-to-end flow against a real Postgres (the SQL adapters, migrations and constraints).

Runs only when TEST_DATABASE_URL points at a disposable database, e.g.
    TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/pooja_test \
        uv run pytest tests/integration
The schema is migrated with Alembic first. Never point this at production.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from free_pooja.container import build_container
from free_pooja.core.config import Environment, Settings
from free_pooja.main import create_app

DB_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DB_URL, reason="TEST_DATABASE_URL not set")
API = "/api/v1"


@pytest.fixture(scope="module", autouse=True)
def migrated() -> None:
    env = {**os.environ, "DATABASE_URL": DB_URL or ""}
    for args in (["downgrade", "base"], ["upgrade", "head"]):
        subprocess.run([sys.executable, "-m", "alembic", *args], check=True, env=env)


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        environment=Environment.TEST,
        database_url=DB_URL,
        local_storage_dir=tmp_path,
        max_orders_per_ip_per_hour=100,
        _env_file=None,
    )
    app = create_app(settings, container_factory=build_container)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def test_flow_persists_order_recordings_job_and_events(
    client: httpx.AsyncClient, order_payload: dict[str, object], tmp_path: Path
) -> None:
    event_id = uuid.uuid4()
    assert (await client.get("/readyz")).status_code == 200

    res = await client.post(f"{API}/orders", json=order_payload)
    assert res.status_code == 201, res.text
    order_id = res.json()["id"]
    headers = {"X-Order-Token": res.json()["access_token"]}

    assert (
        await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    ).is_success
    uploads = [(slot, b"fake-aac") for slot in ["city", "gotra", "parent", "name", "family"]]
    uploads.append(("family", b"family-second-take-webm"))  # re-record in another format
    for slot, content in uploads:
        mime = "audio/webm" if content.endswith(b"webm") else "audio/mp4"
        res = await client.put(
            f"{API}/orders/{order_id}/recordings/{slot}",
            headers=headers,
            files={"file": ("a", content, mime)},
        )
        assert res.status_code == 200, res.text

    res = await client.post(
        f"{API}/events",
        json={
            "session_id": "sess_12345678",
            "events": [
                {"name": "landing", "detail": {"ref": "qr"}, "id": str(event_id)},
                {
                    "name": "mic_allowed",
                    "at": "2026-12-05T12:00:00+05:30",
                    "id": str(uuid.uuid4()),
                },
            ],
        },
    )
    assert res.status_code == 202
    # A retried batch: the event with an id is not stored again.
    res = await client.post(
        f"{API}/events",
        json={"session_id": "sess_12345678", "events": [{"name": "landing", "id": str(event_id)}]},
    )
    assert res.status_code == 202

    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.json()["status"] == "confirmed"
    res = await client.post(f"{API}/orders/{order_id}/complete", headers=headers)
    assert res.json()["status"] == "confirmed"
    res = await client.post(
        f"{API}/orders/{order_id}/dakshina", headers=headers, json={"choice": "later"}
    )
    assert res.is_success

    container = client._transport.app.state.container  # type: ignore[attr-defined]
    async with container.uow_factory() as uow:
        session = uow._session
        jobs = (
            await session.execute(
                text("SELECT stage, status FROM jobs WHERE order_id = :id"), {"id": order_id}
            )
        ).all()
        assert [tuple(j) for j in jobs] == [("assemble", "ready")]
        slots = (
            await session.execute(
                text("SELECT count(*) FROM order_recordings WHERE order_id = :id"), {"id": order_id}
            )
        ).scalar_one()
        assert slots == 5
        family_key, family_mime, family_size = (
            await session.execute(
                text(
                    "SELECT storage_key, mime, size_bytes FROM order_recordings "
                    "WHERE order_id = :id AND slot = 'family'"
                ),
                {"id": order_id},
            )
        ).one()
        # The row and the stored bytes describe the second take; the first is deleted.
        assert family_mime == "audio/webm"
        assert family_size == len(b"family-second-take-webm")
        assert (tmp_path / family_key).read_bytes() == b"family-second-take-webm"
        family_files = list((tmp_path / f"orders/{order_id}/raw").glob("family-*"))
        assert [f.name for f in family_files] == [Path(family_key).name]
        pending_cleanup = (
            await session.execute(text("SELECT count(*) FROM storage_cleanup"))
        ).scalar_one()
        assert pending_cleanup == 0
        anonymous = (
            await session.execute(
                text(
                    "SELECT event, detail, client_event_id FROM order_events "
                    "WHERE order_id IS NULL AND session_id = 'sess_12345678' ORDER BY id"
                )
            )
        ).all()
        assert [(e, d) for e, d, _ in anonymous] == [
            ("landing", {"ref": "qr", "source": "web"}),
            ("mic_allowed", {"source": "web"}),
        ]
        assert anonymous[0][2] == event_id
        events = (
            (
                await session.execute(
                    text("SELECT event FROM order_events WHERE order_id = :id ORDER BY id"),
                    {"id": order_id},
                )
            )
            .scalars()
            .all()
        )
        assert events[0] == "order_created"
        assert "order_confirmed" in events
        assert events.count("order_confirmed") == 1
        dakshina = (
            await session.execute(
                text("SELECT dakshina_tap FROM orders WHERE id = :id"), {"id": order_id}
            )
        ).scalar_one()
        assert dakshina == "later"


async def test_concurrent_creates_respect_ip_cap(
    tmp_path: Path, order_payload: dict[str, object]
) -> None:
    settings = Settings(
        environment=Environment.TEST,
        database_url=DB_URL,
        local_storage_dir=tmp_path,
        max_orders_per_ip_per_hour=3,
        _env_file=None,
    )
    app = create_app(settings, container_factory=build_container)
    async with app.router.lifespan_context(app):
        # A fresh client address, so earlier tests' orders don't count.
        transport = httpx.ASGITransport(app=app, client=(f"192.0.2.{os.getpid() % 250}", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            results = await asyncio.gather(
                *(c.post(f"{API}/orders", json=order_payload) for _ in range(8))
            )
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 201, 201, 429, 429, 429, 429, 429]


async def test_short_code_collision_retries_and_idempotent_create(
    client: httpx.AsyncClient, order_payload: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await client.post(f"{API}/orders", json=order_payload)
    taken = first.json()["short_code"]
    codes = iter([taken, "ZZZZZ9"])
    monkeypatch.setattr("free_pooja.services.orders.generate_short_code", lambda: next(codes))
    res = await client.post(f"{API}/orders", json=order_payload)
    assert res.status_code == 201, res.text
    assert res.json()["short_code"] == "ZZZZZ9"
    monkeypatch.undo()

    key = {"Idempotency-Key": f"submit_{uuid.uuid4().hex}"}
    results = await asyncio.gather(
        *(client.post(f"{API}/orders", json=order_payload, headers=key) for _ in range(3))
    )
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["id"] for r in results}) == 1
    # Racing retries all hold the same, working token.
    assert len({r.json()["access_token"] for r in results}) == 1
    order_id, token = results[0].json()["id"], results[0].json()["access_token"]
    res = await client.get(f"{API}/orders/{order_id}", headers={"X-Order-Token": token})
    assert res.status_code == 200


async def test_sweep_deletes_unreferenced_keys_only(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    container = client._transport.app.state.container  # type: ignore[attr-defined]
    orphan, published = "orders/x/raw/orphan.webm", "orders/x/raw/published.webm"
    for key in (orphan, published):
        await container.storage.put(key, b"x", "audio/webm")
    async with container.uow_factory() as uow:
        session = uow._session
        await uow.storage_cleanup.add(orphan)
        await uow.storage_cleanup.add(published)
        await session.execute(
            text("UPDATE storage_cleanup SET created_at = now() - interval '2 hours'")
        )
        await uow.commit()
    # Pretend `published` is referenced by a recording.
    res = await client.post(
        f"{API}/orders", json={"place_form": "grame", "gender": "f", "intention": "raksha"}
    )
    order_id = res.json()["id"]
    async with container.uow_factory() as uow:
        await uow._session.execute(
            text(
                "INSERT INTO order_recordings (order_id, slot, storage_key, mime, size_bytes) "
                "VALUES (:id, 'name', :key, 'audio/webm', 1)"
            ),
            {"id": order_id, "key": published},
        )
        await uow.commit()

    result = await container.storage_cleanup_service().sweep()
    assert (result.deleted, result.kept_in_use, result.failed) == (1, 1, 0)
    assert not (tmp_path / orphan).exists()
    assert (tmp_path / published).exists()
    async with container.uow_factory() as uow:
        left = (
            await uow._session.execute(text("SELECT count(*) FROM storage_cleanup"))
        ).scalar_one()
    assert left == 0


async def test_concurrent_anonymous_batches_respect_cap(
    tmp_path: Path,
) -> None:
    settings = Settings(
        environment=Environment.TEST,
        database_url=DB_URL,
        local_storage_dir=tmp_path,
        max_anonymous_events_per_ip_per_hour=4,
        _env_file=None,
    )
    app = create_app(settings, container_factory=build_container)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=(f"198.51.100.{os.getpid() % 250}", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:

            def batch() -> dict[str, object]:
                return {
                    "session_id": "sess_concurrent",
                    "events": [{"name": "x", "id": str(uuid.uuid4())} for _ in range(2)],
                }

            batches = [batch() for _ in range(5)]
            results = await asyncio.gather(*(c.post(f"{API}/events", json=b) for b in batches))
            accepted = [b for b, r in zip(batches, results, strict=True) if r.status_code == 202]
            assert sorted(r.status_code for r in results) == [202, 202, 429, 429, 429]
            # Replaying an accepted batch at the cap still succeeds.
            assert (await c.post(f"{API}/events", json=accepted[0])).status_code == 202


async def test_public_config_reads_the_payee_from_site_settings(
    client: httpx.AsyncClient,
) -> None:
    container = client._transport.app.state.container  # type: ignore[attr-defined]
    async with container.uow_factory() as uow:
        session = uow._session
        # The migration created the one row; the table refuses a second one or a bad value.
        for bad in (
            "INSERT INTO site_settings (id) VALUES (2)",
            "UPDATE site_settings SET upi_payee_address = 'not a upi id'",
            "UPDATE site_settings SET upi_qr_payload = 'https://example.com'",
        ):
            with pytest.raises(IntegrityError):
                async with session.begin_nested():
                    await session.execute(text(bad))
        await session.execute(
            text("UPDATE site_settings SET upi_payee_address = 'me@okaxis', upi_qr_payload = ''")
        )
        await uow.commit()
    try:
        upi = (await client.get(f"{API}/config")).json()["upi"]
        assert upi["payee_address"] == "me@okaxis"
        assert upi["qr_payload"] is None
    finally:
        async with container.uow_factory() as uow:
            await uow._session.execute(
                text("UPDATE site_settings SET upi_payee_address = NULL, upi_qr_payload = NULL")
            )
            await uow.commit()
