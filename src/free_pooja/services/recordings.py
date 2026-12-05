"""Voice-slot uploads: the user's own voice for each stop in the sankalp (design 0.2, 0.7)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from free_pooja.domain.enums import RecordingSlot
from free_pooja.domain.errors import (
    PayloadTooLargeError,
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


@dataclass(frozen=True, slots=True)
class UploadPolicy:
    max_bytes: int
    allowed_mime_types: frozenset[str]


def base_mime(content_type: str | None) -> str:
    """`audio/webm;codecs=opus` -> `audio/webm`."""
    return (content_type or "").split(";", 1)[0].strip().lower()


def recording_key(order_id: uuid.UUID, slot: RecordingSlot, mime: str) -> str:
    return f"orders/{order_id}/raw/{slot.value}{_EXTENSIONS.get(mime, '.bin')}"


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
            previous = {r.slot: r for r in await uow.recordings.list_for_order(order_id)}

        # 2) Store the bytes. The key is deterministic, so a retried upload overwrites.
        key = recording_key(order_id, slot, mime)
        await self._storage.put(key, data, content_type or mime)

        # 3) Record it, re-checking state under a row lock (the order may have completed meanwhile).
        recording = Recording(
            order_id=order_id,
            slot=slot,
            storage_key=key,
            mime=content_type or mime,
            size_bytes=len(data),
            duration_s=duration_s,
            uploaded_at=self._clock.now(),
        )
        async with self._uow_factory() as uow:
            order = await load_authorized_order(uow, order_id, token, for_update=True)
            order.ensure_can_record()
            order.touch(self._clock.now())
            await uow.orders.save(order)
            await uow.recordings.upsert(recording)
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

        # A re-recording in another container format leaves the old object behind.
        old = previous.get(slot)
        if old is not None and old.storage_key != key:
            await self._storage.delete(old.storage_key)
        return recording
