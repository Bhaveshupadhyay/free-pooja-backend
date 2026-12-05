"""Domain vocabulary. Values are stored as text in Postgres, so they are stable identifiers."""

from __future__ import annotations

from enum import StrEnum


class OrderStatus(StrEnum):
    """Order lifecycle (design 0.5)."""

    DRAFT = "draft"  # form submitted
    RECORDING = "recording"  # sankalp started, voice clips arriving
    CONFIRMED = "confirmed"  # all required slots uploaded, assemble job queued
    ASSEMBLING = "assembling"
    READY = "ready"
    SCHEDULED = "scheduled"  # WhatsApp message received, muhurat_at set
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    ABANDONED = "abandoned"  # no upload for 2 h
    EXPIRED = "expired"  # ready but no WhatsApp message after 7 days
    FAILED = "failed"  # dead-lettered, needs a human


class OrderChannel(StrEnum):
    WEB = "web"
    WHATSAPP = "whatsapp"


class OrderMode(StrEnum):
    VOICE = "voice"
    READ_ALONG = "read_along"  # no mic: no recordings, generic wording


class Gender(StrEnum):
    MALE = "m"
    FEMALE = "f"


class PlaceForm(StrEnum):
    """Picks the C_2_nagare / C_2_grame chant."""

    NAGARE = "nagare"  # city
    GRAME = "grame"  # village


class Intention(StrEnum):
    SHANTI = "shanti"  # peace
    SAMRIDDHI = "samriddhi"  # prosperity
    RAKSHA = "raksha"  # protection

    @property
    def suite(self) -> Suite:
        return _INTENTION_TO_SUITE[self]


class Suite(StrEnum):
    SHANTI_PATH = "suite1_shanti_path"
    SHRI_SUKTAM = "suite2_shri_suktam"
    RUDRA_MRITYUNJAYA = "suite3_rudra_mrityunjaya"


_INTENTION_TO_SUITE: dict[Intention, Suite] = {
    Intention.SHANTI: Suite.SHANTI_PATH,
    Intention.SAMRIDDHI: Suite.SHRI_SUKTAM,
    Intention.RAKSHA: Suite.RUDRA_MRITYUNJAYA,
}


class RecordingSlot(StrEnum):
    """A point in the sankalp where the user speaks (design 0.12)."""

    REPEAT_1 = "repeat_1"
    REPEAT_2 = "repeat_2"
    REPEAT_3 = "repeat_3"
    CITY = "city"
    GOTRA = "gotra"
    PARENT = "parent"
    NAME = "name"
    FAMILY = "family"

    @property
    def placed_in_recording(self) -> bool:
        """The Vishnu repeats are not placed in the final recording (design 0.7)."""
        return not self.value.startswith("repeat_")


class DakshinaChoice(StrEnum):
    INR_21 = "21"
    INR_51 = "51"
    INR_101 = "101"
    INR_251 = "251"
    CUSTOM = "custom"
    LATER = "later"


class JobStage(StrEnum):
    ASSEMBLE = "assemble"  # CPU worker: clean clips, build the recording (not built yet)
    DELIVER = "deliver"


class JobStatus(StrEnum):
    READY = "ready"
    LEASED = "leased"
    DONE = "done"
    DEAD = "dead"
