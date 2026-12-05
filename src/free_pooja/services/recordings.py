"""Voice-slot uploads: the user's own voice for each stop in the sankalp (design 0.2, 0.7)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from free_pooja.domain.enums import RecordingSlot
from free_pooja.domain.errors import (
    PayloadTooLargeError,
    StorageError,
    UnsupportedMediaTypeError,
    ValidationFailedError,
)
from free_pooja.domain.models import OrderEvent, Recording
from free_pooja.domain.ports import Clock, ObjectStorage, UnitOfWorkFactory
from free_pooja.services.access import load_authorized_order

_EXTENSIONS = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}
_MAX_DURATION_S = 120.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UploadPolicy:
    max_bytes: int
    allowed_mime_types: frozenset[str]


def base_mime(content_type: str | None) -> str:
    """`audio/webm;codecs=opus` -> `audio/webm`."""
    return (content_type or "").split(";", 1)[0].strip().lower()


def recording_key(order_id: uuid.UUID, slot: RecordingSlot, mime: str, upload_id: uuid.UUID) -> str:
    """Every upload gets its own key, so storing a new clip never overwrites the bytes a
    committed recording row points to."""
    ext = _EXTENSIONS.get(mime, ".bin")
    return f"orders/{order_id}/raw/{slot.value}-{upload_id.hex}{ext}"


class RecordingService:
    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        storage: ObjectStorage,
        clock: Clock,
        policy: UploadPolicy,
    ) -> None:
        self._uow_factory = uow_factory
        self._storage = storage
        self._clock = clock
        self._policy = policy

    async def upload(
        self,
        order_id: uuid.UUID,
        token: str,
        slot: RecordingSlot,
        data: bytes,
        content_type: str | None,
        duration_s: float | None,
    ) -> Recording:
        mime = base_mime(content_type)
        if mime not in self._policy.allowed_mime_types:
            raise UnsupportedMediaTypeError(
                "Unsupported audio format.", details={"content_type": mime or None}
            )
        if not data:
            raise ValidationFailedError("The recording is empty.")
        if len(data) > self._policy.max_bytes:
            raise PayloadTooLargeError(
                "The recording is too large.", details={"max_bytes": self._policy.max_bytes}
            )
        if duration_s is not None and not 0 <= duration_s <= _MAX_DURATION_S:
            raise ValidationFailedError("Invalid recording duration.")

        # 1) Check access, and register the attempt's key in the cleanup queue *before*
        #    any bytes are written. Whatever happens next (a storage timeout, a failed or
        #    ambiguous commit, a crash), an object under this key is always tracked.
        key = recording_key(order_id, slot, mime, uuid.uuid4())
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token)
            order.ensure_can_record()
            await uow.storage_cleanup.add(key)
            await uow.commit()

        recording = Recording(
            order_id=order_id,
            slot=slot,
            storage_key=key,
            mime=content_type or mime,
            size_bytes=len(data),
            duration_s=duration_s,
            uploaded_at=self._clock.now(),
        )
        try:
            # 2) Store the bytes. Nothing points to this key yet.
            await self._storage.put(key, data, content_type or mime)

            # 3) Publish it, re-checking state under a row lock (the order may have
            #    completed meanwhile). Claiming the key takes it off the cleanup queue in
            #    the same transaction that points the row at it; the displaced clip goes
            #    onto the queue in that transaction too.
            async with self._uow_factory() as uow:
                order = await load_authorized_order(uow, order_id, token, for_update=True)
                order.ensure_can_record()
                if not await uow.storage_cleanup.claim(key):
                    # A sweeper already removed this (very old) attempt.
                    raise StorageError("The upload took too long. Please record again.")
                displaced = next(
                    (
                        r.storage_key
                        for r in await uow.recordings.list_for_order(order_id)
                        if r.slot is slot
                    ),
                    None,
                )
                order.touch(self._clock.now())
                await uow.orders.save(order)
                await uow.recordings.upsert(recording)
                if displaced is not None:
                    await uow.storage_cleanup.add(displaced)
                await uow.events.add_many(
                    [
                        OrderEvent(
                            name="slot_uploaded",
                            order_id=order_id,
                            detail={"slot": slot.value, "bytes": len(data), "mime": mime},
                        )
                    ]
                )
                await uow.commit()
        except BaseException:
            await self._discard_if_unpublished(key)
            raise

        if displaced is not None:
            await self._clean_up(displaced)
        return recording

    async def _clean_up(self, key: str) -> None:
        """Best effort: the upload already succeeded. On failure the key stays queued and
        `StorageCleanupService.sweep` deletes it later."""
        try:
            await delete_queued_key(self._uow_factory, self._storage, key)
        except Exception:
            logger.warning("replaced clip not deleted yet; left queued", exc_info=True)

    async def _discard_if_unpublished(self, key: str) -> None:
        """After a failure, delete the attempt only if no recording points to it.

        The commit may have succeeded even though it raised (connection lost while the
        reply was in flight), so the outcome is checked in a fresh transaction rather
        than assumed. If even that fails, the key stays queued for the sweeper, which
        makes the same check.

        If the queue row is already gone, a sweeper may have taken it while `put` was
        still running and deleted the object before the write landed. The key is unique
        to this attempt, so it is deleted here unless a recording points to it.
        """
        try:
            if not await delete_queued_key(self._uow_factory, self._storage, key):
                async with self._uow_factory() as uow:
                    if not await uow.recordings.key_in_use(key):
                        await self._storage.delete(key)
        except Exception:
            logger.warning("unpublished clip may be left behind", extra={"key": key}, exc_info=True)


async def delete_queued_key(
    uow_factory: UnitOfWorkFactory, storage: ObjectStorage, key: str
) -> bool:
    """Delete a queued object if no recording references it; True if it was handled.

    The queue row is claimed first and kept until the object is gone, so a concurrent
    publish of the same key waits for this decision (and then fails cleanly).
    """
    async with uow_factory() as uow:
        if not await uow.storage_cleanup.claim(key):
            return False  # published or already cleaned up
        if not await uow.recordings.key_in_use(key):
            await storage.delete(key)
        await uow.commit()
    return True
