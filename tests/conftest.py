from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from free_pooja.container import Container
from free_pooja.core.config import Environment, Settings
from free_pooja.core.security import HmacHasher
from free_pooja.integrations.captcha import NoopCaptchaVerifier
from free_pooja.main import create_app
from free_pooja.repositories.memory import InMemoryUnitOfWorkFactory
from free_pooja.storage.adapters import InMemoryStorage


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 5, 10, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs: float) -> None:
        self.current += timedelta(**kwargs)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        environment=Environment.TEST,
        max_orders_per_ip_per_hour=3,
        whatsapp_number="919999999999",
        upi_payee_address="gauseva@upi",
        _env_file=None,
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def storage() -> InMemoryStorage:
    return InMemoryStorage()


@pytest.fixture
def container(settings: Settings, clock: FakeClock, storage: InMemoryStorage) -> Container:
    return Container(
        settings=settings,
        uow_factory=InMemoryUnitOfWorkFactory(),
        storage=storage,
        captcha=NoopCaptchaVerifier(),
        hasher=HmacHasher("test-salt"),
        clock=clock,
    )


@pytest.fixture
async def client(settings: Settings, container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, container_factory=lambda _: container)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


@pytest.fixture
def order_payload() -> dict[str, object]:
    return {
        "place_form": "nagare",
        "gender": "m",
        "intention": "shanti",
        "has_family": True,
        "session_id": "sess_12345678",
    }
