"""Request/response models: the HTTP contract, kept separate from domain entities."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from free_pooja.domain.enums import (
    DakshinaChoice,
    Gender,
    Intention,
    OrderMode,
    OrderStatus,
    PlaceForm,
    RecordingSlot,
    Suite,
)
from free_pooja.domain.models import DevoteeDetails
from free_pooja.services.orders import OrderView

SessionId = Annotated[str, Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --- Orders ----------------------------------------------------------------------------------


class CreateOrderRequest(ApiModel):
    """Only the choices that change the chant. Everything personal is spoken, not typed."""

    gender: Gender
    place_form: PlaceForm
    intention: Intention
    has_family: bool = False

    session_id: SessionId | None = None
    captcha_token: Annotated[str | None, Field(default=None, max_length=4096)] = None

    def to_details(self) -> DevoteeDetails:
        return DevoteeDetails(
            gender=self.gender,
            place_form=self.place_form,
            intention=self.intention,
            has_family=self.has_family,
        )


class OrderResponse(BaseModel):
    id: uuid.UUID
    short_code: str
    status: OrderStatus
    mode: OrderMode
    intention: Intention
    suite: Suite
    gender: Gender
    place_form: PlaceForm
    has_family: bool
    required_slots: list[RecordingSlot]
    uploaded_slots: list[RecordingSlot]
    missing_slots: list[RecordingSlot]
    created_at: datetime | None
    confirmed_at: datetime | None

    @classmethod
    def from_view(cls, view: OrderView) -> OrderResponse:
        order = view.order
        return cls(
            id=order.id,
            short_code=order.short_code,
            status=order.status,
            mode=order.mode,
            intention=order.details.intention,
            suite=order.details.suite,
            gender=order.details.gender,
            place_form=order.details.place_form,
            has_family=order.details.has_family,
            required_slots=sorted(order.required_slots()),
            uploaded_slots=sorted(view.uploaded_slots),
            missing_slots=sorted(view.missing_slots),
            created_at=order.created_at,
            confirmed_at=order.confirmed_at,
        )


class CreateOrderResponse(OrderResponse):
    access_token: str = Field(
        description="Send as the X-Order-Token header on every later call for this order. "
        "Shown only once."
    )


class StartSankalpRequest(ApiModel):
    # Omit on resume to keep the mode chosen at the first start (voice if never chosen).
    mode: OrderMode | None = None


class RecordingResponse(BaseModel):
    slot: RecordingSlot
    size_bytes: int
    mime: str
    duration_s: float | None
    uploaded_at: datetime | None


class DakshinaRequest(ApiModel):
    choice: DakshinaChoice
    paid_claimed: bool = False


class DakshinaResponse(BaseModel):
    choice: DakshinaChoice | None
    paid_claimed: bool


# --- Events ----------------------------------------------------------------------------------


class EventIn(ApiModel):
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.:-]{0,63}$")]
    detail: dict[str, Any] = Field(default_factory=dict)
    # Must carry a timezone offset (e.g. "2026-12-05T12:00:00+05:30" or "...Z").
    at: AwareDatetime | None = None
    # Random per event (crypto.randomUUID()), kept when the batch is retried, so the
    # retry is stored once. Required: an event without one could be counted twice.
    id: uuid.UUID

    @field_validator("detail")
    @classmethod
    def _small_detail(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(repr(value)) > 2000:
            raise ValueError("detail is too large")
        return value


class TrackEventsRequest(ApiModel):
    session_id: SessionId
    order_id: uuid.UUID | None = None
    events: Annotated[list[EventIn], Field(min_length=1, max_length=50)]


class TrackEventsResponse(BaseModel):
    accepted: int


# --- Public config ---------------------------------------------------------------------------


class UpiConfig(BaseModel):
    payee_address: str
    payee_name: str
    # The payee's own QR link; when set, the site uses it exactly as given.
    qr_payload: str | None = None


class PublicConfigResponse(BaseModel):
    whatsapp_number: str
    upi: UpiConfig
    dakshina_amounts: list[int]
    turnstile_site_key: str | None
    max_upload_bytes: int
    asset_version: int
    # Where the Pandit videos are streamed from, version folder included
    # (e.g. https://media.example.com/v1); null until configured.
    media_base_url: str | None
