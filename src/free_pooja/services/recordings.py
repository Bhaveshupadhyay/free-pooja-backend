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

        # 1) Check access without holding a transaction open during the upload.
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token)
            order.ensure_can_record()

        # 2) Store the bytes under a key no other upload uses. Nothing points to it yet.
        key = recording_key(order_id, slot, mime, uuid.uuid4())
        await self._storage.put(key, data, content_type or mime)

        # 3) Publish it, re-checking state under a row lock (the order may have completed
        #    meanwhile). The displaced clip is read under the same lock and queued for
        #    deletion in the same transaction, so its cleanup survives a failed delete.
        recording = Recording(
            order_id=order_id,
            slot=slot,
            storage_key=key,
            mime=content_type or mime,
            size_bytes=len(data),
            duration_s=duration_s,
            uploaded_at=self._clock.now(),
        )
        committed = False
        try:
            async with self._uow_factory() as uow:
                order = await load_authorized_order(uow, order_id, token, for_update=True)
                order.ensure_can_record()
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
                committed = True
        except BaseException:
            if not committed:
                # Never published: remove only this attempt's object. The committed
                # clip, if any, is untouched.
                await self._delete_quietly(key)
            raise

        if displaced is not None:
            await self._clean_up(displaced)
        return recording

    async def _clean_up(self, key: str) -> None:
        """Best effort: the upload already succeeded. A failure leaves the key queued in
        storage_cleanup for a later sweep instead of failing the request."""
        try:
            await self._storage.delete(key)
            async with self._uow_factory() as uow:
                await uow.storage_cleanup.remove(key)
                await uow.commit()
        except Exception:
            logger.warning("replaced clip not deleted yet; left queued", exc_info=True)

    async def _delete_quietly(self, key: str) -> None:
        try:
            await self._storage.delete(key)
        except StorageError:
            logger.warning("could not delete an unpublished clip", exc_info=True)
