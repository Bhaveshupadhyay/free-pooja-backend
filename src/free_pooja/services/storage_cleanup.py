"""Drain the storage_cleanup queue: delete clips no recording points to.

Run it on a schedule (`make sweep-storage`, or `python -m free_pooja.cleanup` from cron
or a scheduled container). It retries deletes that failed during an upload, and removes
objects left by uploads that never got published (storage timeouts, crashes, failed or
ambiguous commits).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from free_pooja.domain.ports import Clock, ObjectStorage, UnitOfWorkFactory

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SweepResult:
    deleted: int
    kept_in_use: int
    failed: int


class StorageCleanupService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        storage: ObjectStorage,
        clock: Clock,
        grace: timedelta = timedelta(hours=1),
    ) -> None:
        self._uow_factory = uow_factory
        self._storage = storage
        self._clock = clock
        # Keys younger than this may belong to an upload still in progress.
        self._grace = grace

    async def sweep(self, batch_size: int = 100) -> SweepResult:
        deleted = kept = failed = 0
        cutoff = self._clock.now() - self._grace
        seen: set[str] = set()
        while True:
            async with self._uow_factory() as uow:
                keys = [
                    k
                    for k in await uow.storage_cleanup.claim_stale(cutoff, batch_size)
                    if k not in seen
                ]
            if not keys:
                break
            for key in keys:
                seen.add(key)
                try:
                    outcome = await self._delete_one(key)
                except Exception:
                    failed += 1
                    logger.warning("storage cleanup failed; will retry", exc_info=True)
                    continue
                if outcome == "deleted":
                    deleted += 1
                elif outcome == "in_use":
                    kept += 1
        logger.info(
            "storage sweep done",
            extra={"deleted": deleted, "kept_in_use": kept, "failed": failed},
        )
        return SweepResult(deleted=deleted, kept_in_use=kept, failed=failed)

    async def _delete_one(self, key: str) -> str:
        # One transaction per key: the queue row stays locked until its object is gone,
        # and a failed delete rolls back so the key stays queued.
        async with self._uow_factory() as uow:
            if not await uow.storage_cleanup.claim(key):
                return "gone"
            in_use = await uow.recordings.key_in_use(key)
            if not in_use:
                await self._storage.delete(key)
            await uow.commit()
        return "in_use" if in_use else "deleted"
