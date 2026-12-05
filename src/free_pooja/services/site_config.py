"""The UPI payee the site shows: the environment's values, overridden by the site_settings row.

The row lets the team switch the payee (e.g. from a merchant QR to a personal UPI ID)
in the database, without editing .env and restarting the server.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from free_pooja.core.config import check_upi_qr_payload
from free_pooja.domain.models import SiteSettings
from free_pooja.domain.ports import Clock, UnitOfWorkFactory

logger = logging.getLogger(__name__)

_UPI_ADDRESS = re.compile(r"[^@\s]+@[^@\s]+")


@dataclass(frozen=True)
class UpiPayee:
    payee_address: str
    payee_name: str
    # The payee's own QR link, used by the site exactly as given; None when there is none.
    qr_payload: str | None


class SiteConfigService:
    """Reads the row at most once per `ttl`: GET /config runs on every page load, and a
    change in the table only needs to show up within seconds. If the database can't be
    read, the last payee read is kept (the environment's, until a read succeeds).

    Keeps its cache between requests, so the container holds a single instance.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        defaults: UpiPayee,
        ttl: timedelta,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._defaults = defaults
        self._ttl = ttl
        self._cached: UpiPayee | None = None
        self._expires_at: datetime | None = None
        # One refresh at a time: requests that find the cache expired together share a read.
        self._refresh = asyncio.Lock()

    def _fresh(self) -> UpiPayee | None:
        if self._expires_at is not None and self._clock.now() < self._expires_at:
            return self._cached
        return None

    async def upi_payee(self) -> UpiPayee:
        if (payee := self._fresh()) is not None:
            return payee
        async with self._refresh:
            # Another request may have refreshed it while this one waited.
            if (payee := self._fresh()) is not None:
                return payee
            return await self._read()

    async def _read(self) -> UpiPayee:
        now = self._clock.now()
        try:
            async with self._uow_factory() as uow:
                row = await uow.site_settings.get()
            payee = self._merge(row)
        except Exception:
            logger.warning(
                "could not read site_settings; keeping the last UPI payee", exc_info=True
            )
            payee = self._cached or self._defaults
        self._cached, self._expires_at = payee, now + self._ttl
        return payee

    def _merge(self, row: SiteSettings) -> UpiPayee:
        """Each column that is set and valid wins; anything else falls back to the default,
        except the QR, which falls back only while the payee is the default one.

        The table's CHECK constraints already refuse bad values; this is a second guard.
        """
        address = self._defaults.payee_address
        if row.upi_payee_address is not None:
            if _UPI_ADDRESS.fullmatch(row.upi_payee_address.strip()):
                address = row.upi_payee_address.strip()
            else:
                logger.warning("site_settings.upi_payee_address is not a UPI ID; ignored")

        name = self._defaults.payee_name
        if row.upi_payee_name is not None and row.upi_payee_name.strip():
            name = row.upi_payee_name.strip()

        # The .env QR belongs to the .env payee: a different UPI ID set in the table doesn't
        # inherit it (the site would otherwise keep opening the old payee's QR link).
        qr_payload = self._defaults.qr_payload if address == self._defaults.payee_address else None
        if row.upi_qr_payload is not None:
            try:
                qr_payload = check_upi_qr_payload(row.upi_qr_payload) or None
            except ValueError:
                logger.warning("site_settings.upi_qr_payload is not a upi://pay link; ignored")

        return UpiPayee(payee_address=address, payee_name=name, qr_payload=qr_payload)
