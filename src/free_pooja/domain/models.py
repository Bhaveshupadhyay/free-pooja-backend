"""Domain entities: plain dataclasses with the business rules, no database or HTTP code.

The persistence layer maps these to and from tables, so the storage technology can
change without touching the rules here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from free_pooja.domain.enums import (
    DakshinaChoice,
    Gender,
    Intention,
    JobStage,
    JobStatus,
    OrderChannel,
    OrderMode,
    OrderStatus,
    PlaceForm,
    RecordingSlot,
    Suite,
)
from free_pooja.domain.errors import InvalidStateError

# Statuses in which the user may still upload or re-record a slot.
_RECORDABLE = frozenset({OrderStatus.DRAFT, OrderStatus.RECORDING})
# Slots the assembled recording needs in voice mode. FAMILY is added when family names exist.
BASE_REQUIRED_SLOTS: frozenset[RecordingSlot] = frozenset(
    {RecordingSlot.CITY, RecordingSlot.GOTRA, RecordingSlot.PARENT, RecordingSlot.NAME}
)


@dataclass(slots=True, kw_only=True)
class DevoteeDetails:
    """The user's choices from the form: only what changes the chant, nothing they speak.

    Name, parent, gotra, city and family are said aloud and recorded per slot. The text
    fields stay empty in the MVP; a later transcription step (speech-to-text on the
    recordings) can fill them for Phase 2, where the Pandit chants the names himself.
    """

    gender: Gender  # picks C_4m/C_4f, C_5m/C_5f
    place_form: PlaceForm  # picks C_2_nagare/C_2_grame
    intention: Intention  # picks the mantra suite
    has_family: bool = False  # adds the family stop

    name: str | None = None
    parent_name: str | None = None
    gotra: str | None = None
    city: str | None = None
    family_names: str | None = None
    name_dev: str | None = None
    parent_name_dev: str | None = None
    gotra_dev: str | None = None
    city_dev: str | None = None
    family_names_dev: str | None = None

    @property
    def suite(self) -> Suite:
        return self.intention.suite


@dataclass(slots=True, kw_only=True)
class Order:
    id: uuid.UUID
    short_code: str
    access_token_hash: str
    details: DevoteeDetails
    status: OrderStatus = OrderStatus.DRAFT
    channel: OrderChannel = OrderChannel.WEB
    mode: OrderMode = OrderMode.VOICE
    asset_version: int = 1
    ip_hash: str | None = None
    session_id: str | None = None
    # SHA-256 of the client's Idempotency-Key, so a retried create returns this order.
    idempotency_key_hash: str | None = None
    dakshina_tap: DakshinaChoice | None = None
    dakshina_paid_claimed: bool = False
    wa_message_at: datetime | None = None
    muhurat_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    sankalp_started_at: datetime | None = None
    confirmed_at: datetime | None = None
    last_activity_at: datetime | None = None

    # --- Rules ----------------------------------------------------------------------------

    def required_slots(self) -> frozenset[RecordingSlot]:
        if self.mode is OrderMode.READ_ALONG:
            return frozenset()
        if self.details.has_family:
            return BASE_REQUIRED_SLOTS | {RecordingSlot.FAMILY}
        return BASE_REQUIRED_SLOTS

    def start_sankalp(self, mode: OrderMode | None, now: datetime) -> None:
        """draft -> recording. Repeating the call (resume after reload) is allowed.

        The mode is fixed by the first start. A resume that omits it keeps the stored
        mode; a resume that asks for a different one is rejected, because switching would
        change which recordings the order needs.
        """
        if self.status not in _RECORDABLE:
            raise InvalidStateError(
                "The sankalp for this order has already finished.",
                details={"status": self.status.value},
            )
        if self.status is OrderStatus.RECORDING:
            if mode is not None and mode is not self.mode:
                raise InvalidStateError(
                    "The sankalp was started in another mode.",
                    details={"mode": self.mode.value},
                )
        else:
            self.mode = mode or OrderMode.VOICE
        self.status = OrderStatus.RECORDING
        if self.sankalp_started_at is None:
            self.sankalp_started_at = now
        self.touch(now)

    def ensure_can_record(self) -> None:
        if self.status not in _RECORDABLE:
            raise InvalidStateError(
                "Recordings can no longer be changed for this order.",
                details={"status": self.status.value},
            )
        if self.mode is OrderMode.READ_ALONG:
            raise InvalidStateError("This order is in read-along mode and takes no recordings.")

    def confirm(self, uploaded: set[RecordingSlot], now: datetime) -> bool:
        """recording -> confirmed. Returns False when already confirmed (idempotent)."""
        if self.is_confirmed_or_later:
            return False
        if self.status is not OrderStatus.RECORDING:
            raise InvalidStateError(
                "Start the sankalp before completing it.", details={"status": self.status.value}
            )
        missing = sorted(slot.value for slot in self.required_slots() - uploaded)
        if missing:
            raise InvalidStateError(
                "Some voice recordings have not been uploaded yet.",
                details={"missing_slots": missing},
            )
        self.status = OrderStatus.CONFIRMED
        self.confirmed_at = now
        self.touch(now)
        return True

    def record_dakshina(self, choice: DakshinaChoice, paid_claimed: bool, now: datetime) -> bool:
        """Returns False when nothing changed (a retried request), so no event is written."""
        paid = self.dakshina_paid_claimed or paid_claimed
        changed = choice is not self.dakshina_tap or paid != self.dakshina_paid_claimed
        self.dakshina_tap = choice
        self.dakshina_paid_claimed = paid
        self.touch(now)
        return changed

    def touch(self, now: datetime) -> None:
        self.last_activity_at = now

    @property
    def is_confirmed_or_later(self) -> bool:
        return self.status not in {
            OrderStatus.DRAFT,
            OrderStatus.RECORDING,
            OrderStatus.ABANDONED,
        }


@dataclass(slots=True, kw_only=True)
class Recording:
    order_id: uuid.UUID
    slot: RecordingSlot
    storage_key: str
    mime: str
    size_bytes: int
    duration_s: float | None = None
    speech_s: float | None = None  # filled in later by the cleaner
    uploaded_at: datetime | None = None


@dataclass(slots=True, kw_only=True)
class Job:
    order_id: uuid.UUID
    stage: JobStage
    id: int | None = None
    status: JobStatus = JobStatus.READY
    priority: int = 100
    attempts: int = 0
    max_attempts: int = 5
    run_after: datetime | None = None
    last_error: str | None = None


@dataclass(slots=True, kw_only=True)
class OrderEvent:
    """Append-only funnel / audit event (design 0.10, 9)."""

    name: str
    order_id: uuid.UUID | None = None
    session_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    at: datetime | None = None
    # Client-chosen id for website events: a retried batch is not stored twice.
    client_event_id: uuid.UUID | None = None
    # Keyed hash of the sender's IP, for the anonymous-event volume limit.
    ip_hash: str | None = None
    # Server time the event was received (never the client's `at`); the volume limit
    # counts by this.
    received_at: datetime | None = None


@dataclass(frozen=True)
class SiteSettings:
    """Values the team can change in the database (the one site_settings row) without a
    redeploy. None means "not set there": the environment's value is used instead.

    upi_qr_payload: an empty string means "no QR", which overrides one set in the
    environment. A UPI ID other than the environment's never uses the environment's QR.
    """

    upi_payee_address: str | None = None
    upi_payee_name: str | None = None
    upi_qr_payload: str | None = None
