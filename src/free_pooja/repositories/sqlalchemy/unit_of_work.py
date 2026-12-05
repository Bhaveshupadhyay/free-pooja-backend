"""SQLAlchemy unit of work: one session, one transaction, all repositories share it."""

from __future__ import annotations

from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from free_pooja.repositories.sqlalchemy.repositories import (
    SqlEventRepository,
    SqlJobQueue,
    SqlOrderRepository,
    SqlRecordingRepository,
    SqlSiteSettingsRepository,
    SqlStorageCleanupQueue,
)


class SqlAlchemyUnitOfWork:
    orders: SqlOrderRepository
    recordings: SqlRecordingRepository
    jobs: SqlJobQueue
    events: SqlEventRepository
    storage_cleanup: SqlStorageCleanupQueue
    site_settings: SqlSiteSettingsRepository

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> Self:
        self._session = self._session_factory()
        self.orders = SqlOrderRepository(self._session)
        self.recordings = SqlRecordingRepository(self._session)
        self.jobs = SqlJobQueue(self._session)
        self.events = SqlEventRepository(self._session)
        self.storage_cleanup = SqlStorageCleanupQueue(self._session)
        self.site_settings = SqlSiteSettingsRepository(self._session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        assert self._session is not None
        try:
            # Anything not explicitly committed is discarded.
            await self._session.rollback()
        finally:
            await self._session.close()
            self._session = None

    async def commit(self) -> None:
        assert self._session is not None
        await self._session.commit()

    async def rollback(self) -> None:
        assert self._session is not None
        await self._session.rollback()


class SqlAlchemyUnitOfWorkFactory:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def __call__(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(self._session_factory)
