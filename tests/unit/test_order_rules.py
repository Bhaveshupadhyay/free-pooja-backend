from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from free_pooja.core.security import SHORT_CODE_ALPHABET, generate_short_code
from free_pooja.domain.enums import (
    Gender,
    Intention,
    OrderMode,
    OrderStatus,
    PlaceForm,
    RecordingSlot,
    Suite,
)
from free_pooja.domain.errors import InvalidStateError
from free_pooja.domain.models import DevoteeDetails, Order

NOW = datetime(2026, 12, 5, tzinfo=UTC)


def make_order(**details: object) -> Order:
    base: dict[str, object] = {
        "place_form": PlaceForm.NAGARE,
        "gender": Gender.MALE,
        "intention": Intention.RAKSHA,
    }
    return Order(
        id=uuid.uuid4(),
        short_code="ABC234",
        access_token_hash="x",
        details=DevoteeDetails(**{**base, **details}),  # type: ignore[arg-type]
    )


def test_intention_picks_suite() -> None:
    assert make_order().details.suite is Suite.RUDRA_MRITYUNJAYA


def test_cannot_complete_before_starting() -> None:
    with pytest.raises(InvalidStateError):
        make_order().confirm(set(), NOW)


def test_confirm_requires_slots_then_is_idempotent() -> None:
    order = make_order()
    order.start_sankalp(OrderMode.VOICE, NOW)
    slots = {RecordingSlot.CITY, RecordingSlot.GOTRA, RecordingSlot.PARENT, RecordingSlot.NAME}
    assert order.confirm(slots, NOW) is True
    assert order.status is OrderStatus.CONFIRMED
    assert order.confirm(slots, NOW) is False


def test_cannot_restart_after_confirm() -> None:
    order = make_order()
    order.start_sankalp(OrderMode.READ_ALONG, NOW)
    order.confirm(set(), NOW)
    with pytest.raises(InvalidStateError):
        order.start_sankalp(OrderMode.VOICE, NOW)


def test_repeats_are_not_placed_in_recording() -> None:
    assert not RecordingSlot.REPEAT_2.placed_in_recording
    assert RecordingSlot.NAME.placed_in_recording


def test_short_code_alphabet_is_unambiguous() -> None:
    code = generate_short_code()
    assert len(code) == 6
    assert set(code) <= set(SHORT_CODE_ALPHABET)
    assert not set("01OIL") & set(SHORT_CODE_ALPHABET)
