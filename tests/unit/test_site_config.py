from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Self, cast

from free_pooja.domain.models import SiteSettings
from free_pooja.domain.ports import UnitOfWorkFactory
from free_pooja.repositories.memory import InMemoryUnitOfWork, InMemoryUnitOfWorkFactory
from free_pooja.services.site_config import SiteConfigService, UpiPayee
from tests.conftest import FakeClock

MERCHANT_QR = "upi://pay?pa=shop@paytm&pn=Shop&sign=MEQ+/x=="
ENV = UpiPayee(payee_address="shop@paytm", payee_name="Gau Seva", qr_payload=MERCHANT_QR)


def _service(
    uow: InMemoryUnitOfWorkFactory, clock: FakeClock, ttl: float = 30
) -> SiteConfigService:
    return SiteConfigService(uow, clock, ENV, timedelta(seconds=ttl))


async def test_uses_the_environment_when_the_row_is_empty() -> None:
    assert await _service(InMemoryUnitOfWorkFactory(), FakeClock()).upi_payee() == ENV


async def test_row_values_win_and_an_empty_qr_clears_the_merchant_qr() -> None:
    uow = InMemoryUnitOfWorkFactory()
    uow.store.site_settings = SiteSettings(upi_payee_address=" me@okaxis ", upi_qr_payload="")
    payee = await _service(uow, FakeClock()).upi_payee()
    assert payee == UpiPayee(payee_address="me@okaxis", payee_name="Gau Seva", qr_payload=None)


async def test_a_new_payee_in_the_row_does_not_inherit_the_environment_qr() -> None:
    uow = InMemoryUnitOfWorkFactory()
    uow.store.site_settings = SiteSettings(upi_payee_address="me@okaxis")  # QR left NULL
    payee = await _service(uow, FakeClock()).upi_payee()
    assert payee == UpiPayee(payee_address="me@okaxis", payee_name="Gau Seva", qr_payload=None)

    # The same payee as .env keeps the .env QR, and a QR set in the row is used as given.
    uow.store.site_settings = SiteSettings(upi_payee_address="shop@paytm")
    assert (await _service(uow, FakeClock()).upi_payee()).qr_payload == MERCHANT_QR
    own_qr = "upi://pay?pa=me@okaxis&pn=Me&sign=abc"
    uow.store.site_settings = SiteSettings(upi_payee_address="me@okaxis", upi_qr_payload=own_qr)
    assert (await _service(uow, FakeClock()).upi_payee()).qr_payload == own_qr


async def test_invalid_row_values_fall_back_to_the_environment() -> None:
    uow = InMemoryUnitOfWorkFactory()
    uow.store.site_settings = SiteSettings(
        upi_payee_address="not a upi id", upi_payee_name="  ", upi_qr_payload="https://x"
    )
    assert await _service(uow, FakeClock()).upi_payee() == ENV


async def test_reads_the_row_again_once_the_cache_expires() -> None:
    uow, clock = InMemoryUnitOfWorkFactory(), FakeClock()
    service = _service(uow, clock)
    assert (await service.upi_payee()).payee_address == "shop@paytm"

    uow.store.site_settings = SiteSettings(upi_payee_address="me@okaxis")
    clock.advance(seconds=29)
    assert (await service.upi_payee()).payee_address == "shop@paytm"
    clock.advance(seconds=1)
    assert (await service.upi_payee()).payee_address == "me@okaxis"


class FlakyUow:
    """A unit-of-work factory whose database can be switched off."""

    def __init__(self, inner: InMemoryUnitOfWorkFactory) -> None:
        self.inner, self.down = inner, False

    def __call__(self) -> InMemoryUnitOfWork:
        if self.down:
            raise ConnectionError("database down")
        return self.inner()


async def test_keeps_the_last_payee_when_the_database_fails() -> None:
    inner, clock = InMemoryUnitOfWorkFactory(), FakeClock()
    inner.store.site_settings = SiteSettings(upi_payee_address="me@okaxis")
    uow = FlakyUow(inner)
    service = SiteConfigService(uow, clock, ENV, timedelta(0))
    assert (await service.upi_payee()).payee_address == "me@okaxis"

    uow.down = True
    assert (await service.upi_payee()).payee_address == "me@okaxis"
    # Before any successful read, the environment's payee is used.
    assert await SiteConfigService(uow, clock, ENV, timedelta(0)).upi_payee() == ENV


class _SlowSiteSettings:
    async def get(self) -> SiteSettings:
        await asyncio.sleep(0.01)  # lets the other requests reach the cache check
        return SiteSettings(upi_payee_address="me@okaxis")


class _SlowUow:
    site_settings = _SlowSiteSettings()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class SlowUowFactory:
    """Opens units of work whose site_settings read takes a moment, and counts them."""

    def __init__(self) -> None:
        self.opened = 0

    def __call__(self) -> _SlowUow:
        self.opened += 1
        return _SlowUow()


async def test_requests_at_expiry_share_one_read() -> None:
    uow = SlowUowFactory()
    service = SiteConfigService(cast(UnitOfWorkFactory, uow), FakeClock(), ENV, timedelta(30))
    payees = await asyncio.gather(*(service.upi_payee() for _ in range(5)))
    assert {p.payee_address for p in payees} == {"me@okaxis"}
    assert uow.opened == 1
