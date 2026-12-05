from __future__ import annotations

from datetime import timedelta

from free_pooja.domain.models import SiteSettings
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
