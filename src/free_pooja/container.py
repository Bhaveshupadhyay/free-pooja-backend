"""Composition root: the one place that decides which adapter backs each port.

Everything else receives its collaborators through constructors (services) or FastAPI
dependencies (routes). To swap an implementation (S3 instead of Supabase Storage, SQS
instead of the Postgres queue, a WhatsApp channel...), change only this file.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from free_pooja.core.config import Settings, StorageBackend
from free_pooja.core.security import HmacHasher, SystemClock
from free_pooja.db.engine import create_engine, create_session_factory
from free_pooja.domain.ports import (
    CaptchaVerifier,
    Clock,
    Hasher,
    ObjectStorage,
    UnitOfWorkFactory,
)
from free_pooja.integrations.captcha import NoopCaptchaVerifier, TurnstileVerifier
from free_pooja.repositories.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWorkFactory
from free_pooja.services.events import EventPolicy, EventService
from free_pooja.services.orders import OrderPolicy, OrderService
from free_pooja.services.recordings import RecordingService, UploadPolicy
from free_pooja.services.site_config import SiteConfigService, UpiPayee
from free_pooja.services.storage_cleanup import StorageCleanupService
from free_pooja.storage.adapters import LocalFileStorage, R2Storage, SupabaseStorage

HealthCheck = Callable[[], Awaitable[None]]
Closer = Callable[[], Awaitable[None]]


async def _always_healthy() -> None:
    return None


@dataclass
class Container:
    settings: Settings
    uow_factory: UnitOfWorkFactory
    storage: ObjectStorage
    captcha: CaptchaVerifier
    hasher: Hasher
    clock: Clock
    db_health_check: HealthCheck = _always_healthy
    _closers: list[Closer] = field(default_factory=list)
    # Unlike the other services it keeps a cache, so there is one per container.
    _site_config: SiteConfigService | None = field(default=None, init=False, repr=False)

    # --- Service factories (cheap; services are stateless) ----------------------------------

    def order_service(self) -> OrderService:
        return OrderService(
            uow_factory=self.uow_factory,
            captcha=self.captcha,
            hasher=self.hasher,
            clock=self.clock,
            policy=OrderPolicy(
                max_orders_per_ip_per_hour=self.settings.max_orders_per_ip_per_hour,
                asset_version=self.settings.asset_version,
            ),
        )

    def recording_service(self) -> RecordingService:
        return RecordingService(
            uow_factory=self.uow_factory,
            storage=self.storage,
            clock=self.clock,
            policy=UploadPolicy(
                max_bytes=self.settings.max_upload_bytes,
                allowed_mime_types=frozenset(self.settings.allowed_audio_mime_types),
            ),
        )

    def event_service(self) -> EventService:
        return EventService(
            uow_factory=self.uow_factory,
            clock=self.clock,
            hasher=self.hasher,
            policy=EventPolicy(
                max_anonymous_events_per_ip_per_hour=(
                    self.settings.max_anonymous_events_per_ip_per_hour
                ),
            ),
        )

    def storage_cleanup_service(self) -> StorageCleanupService:
        return StorageCleanupService(
            uow_factory=self.uow_factory, storage=self.storage, clock=self.clock
        )

    def site_config_service(self) -> SiteConfigService:
        if self._site_config is None:
            self._site_config = SiteConfigService(
                uow_factory=self.uow_factory,
                clock=self.clock,
                defaults=UpiPayee(
                    payee_address=self.settings.upi_payee_address,
                    payee_name=self.settings.upi_payee_name,
                    qr_payload=self.settings.upi_qr_payload or None,
                ),
                ttl=timedelta(seconds=self.settings.site_settings_cache_seconds),
            )
        return self._site_config

    # --- Lifecycle ---------------------------------------------------------------------------

    def on_close(self, closer: Closer) -> None:
        self._closers.append(closer)

    async def aclose(self) -> None:
        for closer in reversed(self._closers):
            await closer()
        self._closers.clear()


def build_storage(settings: Settings, http: httpx.AsyncClient) -> ObjectStorage:
    match settings.storage_backend:
        case StorageBackend.SUPABASE:
            if (
                not settings.supabase_url
                or not settings.supabase_service_role_key.get_secret_value()
            ):
                raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")
            return SupabaseStorage(
                http,
                settings.supabase_url,
                settings.supabase_service_role_key.get_secret_value(),
                settings.supabase_storage_bucket,
            )
        case StorageBackend.R2:
            secret = settings.r2_secret_access_key.get_secret_value()
            if not (settings.r2_account_id and settings.r2_access_key_id and secret):
                raise RuntimeError(
                    "R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required"
                )
            return R2Storage(
                http,
                settings.r2_account_id,
                settings.r2_access_key_id,
                secret,
                settings.r2_bucket,
            )
        case StorageBackend.LOCAL:
            return LocalFileStorage(settings.local_storage_dir)


def build_captcha(settings: Settings, http: httpx.AsyncClient) -> CaptchaVerifier:
    if settings.captcha_enabled:
        return TurnstileVerifier(http, settings.turnstile_secret_key.get_secret_value())
    return NoopCaptchaVerifier()


def build_container(settings: Settings) -> Container:
    engine: AsyncEngine = create_engine(settings)
    http = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    async def db_health_check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    container = Container(
        settings=settings,
        uow_factory=SqlAlchemyUnitOfWorkFactory(create_session_factory(engine)),
        storage=build_storage(settings, http),
        captcha=build_captcha(settings, http),
        hasher=HmacHasher(settings.hash_salt.get_secret_value()),
        clock=SystemClock(),
        db_health_check=db_health_check,
    )
    container.on_close(engine.dispose)
    container.on_close(http.aclose)
    return container
