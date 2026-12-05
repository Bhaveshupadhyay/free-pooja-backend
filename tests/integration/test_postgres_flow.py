"""End-to-end flow against a real Postgres (the SQL adapters, migrations and constraints).

Runs only when TEST_DATABASE_URL points at a disposable database, e.g.
    TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/pooja_test \
        uv run pytest tests/integration
The schema is migrated with Alembic first. Never point this at production.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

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
    client: httpx.AsyncClient, order_payload: dict[str, object]
) -> None:
    assert (await client.get("/readyz")).status_code == 200

    res = await client.post(f"{API}/orders", json=order_payload)
    assert res.status_code == 201, res.text
    order_id = res.json()["id"]
    headers = {"X-Order-Token": res.json()["access_token"]}

    assert (
        await client.post(f"{API}/orders/{order_id}/start", headers=headers, json={})
    ).is_success
    for slot in ["city", "gotra", "parent", "name", "family", "family"]:  # re-record family
        res = await client.put(
            f"{API}/orders/{order_id}/recordings/{slot}",
            headers=headers,
            files={"file": ("a.m4a", b"fake-aac", "audio/mp4")},
        )
        assert res.status_code == 200, res.text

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
