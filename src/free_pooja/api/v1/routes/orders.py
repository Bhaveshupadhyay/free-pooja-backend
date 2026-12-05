from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, File, Form, UploadFile, status

from free_pooja.api.deps import (
    ClientContextDep,
    IdempotencyKey,
    OrderServiceDep,
    OrderToken,
    RecordingServiceDep,
    SettingsDep,
)
from free_pooja.api.v1.schemas import (
    CreateOrderRequest,
    CreateOrderResponse,
    DakshinaRequest,
    DakshinaResponse,
    OrderResponse,
    RecordingResponse,
    StartSankalpRequest,
)
from free_pooja.domain.enums import RecordingSlot
from free_pooja.domain.errors import PayloadTooLargeError
from free_pooja.services.orders import OrderView

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=CreateOrderResponse,
    summary="Submit the form and create a draft order",
)
async def create_order(
    body: CreateOrderRequest,
    service: OrderServiceDep,
    client: ClientContextDep,
    idempotency_key: IdempotencyKey = None,
) -> CreateOrderResponse:
    created = await service.create_order(
        body.to_details(),
        replace(client, session_id=body.session_id),
        body.captcha_token,
        idempotency_key=idempotency_key,
    )
    # A retried create can return an order that already has clips.
    view = OrderView(order=created.order, recordings=created.recordings)
    return CreateOrderResponse(
        **OrderResponse.from_view(view).model_dump(), access_token=created.access_token
    )


@router.get("/{order_id}", response_model=OrderResponse, summary="Order status")
async def get_order(
    order_id: uuid.UUID, token: OrderToken, service: OrderServiceDep
) -> OrderResponse:
    return OrderResponse.from_view(await service.get_order(order_id, token))


@router.post(
    "/{order_id}/start",
    response_model=OrderResponse,
    summary="The user tapped 'पूजा आरम्भ करें' (idempotent; also used to resume)",
)
async def start_sankalp(
    order_id: uuid.UUID, body: StartSankalpRequest, token: OrderToken, service: OrderServiceDep
) -> OrderResponse:
    return OrderResponse.from_view(await service.start_sankalp(order_id, token, body.mode))


@router.put(
    "/{order_id}/recordings/{slot}",
    response_model=RecordingResponse,
    summary="Upload (or replace) the user's voice clip for one stop",
)
async def upload_recording(
    order_id: uuid.UUID,
    slot: RecordingSlot,
    token: OrderToken,
    service: RecordingServiceDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File(description="MediaRecorder blob (WebM/Opus or MP4/AAC)")],
    duration_s: Annotated[float | None, Form(ge=0, le=120)] = None,
) -> RecordingResponse:
    # BodySizeLimitMiddleware already refused bodies far over the limit before parsing;
    # this is the exact per-file check.
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise PayloadTooLargeError(
            "The recording is too large.", details={"max_bytes": settings.max_upload_bytes}
        )
    data = await file.read(settings.max_upload_bytes + 1)
    recording = await service.upload(order_id, token, slot, data, file.content_type, duration_s)
    return RecordingResponse(
        slot=recording.slot,
        size_bytes=recording.size_bytes,
        mime=recording.mime,
        duration_s=recording.duration_s,
        uploaded_at=recording.uploaded_at,
    )


@router.post(
    "/{order_id}/complete",
    response_model=OrderResponse,
    summary="Sankalp finished: confirm the order and queue it for assembly (idempotent)",
)
async def complete_sankalp(
    order_id: uuid.UUID, token: OrderToken, service: OrderServiceDep
) -> OrderResponse:
    return OrderResponse.from_view(await service.complete_sankalp(order_id, token))


@router.post(
    "/{order_id}/dakshina",
    response_model=DakshinaResponse,
    summary="Record the dakshina chip tapped, 'later', or 'दक्षिणा दे दी' (honour system)",
)
async def record_dakshina(
    order_id: uuid.UUID, body: DakshinaRequest, token: OrderToken, service: OrderServiceDep
) -> DakshinaResponse:
    order = await service.record_dakshina(order_id, token, body.choice, body.paid_claimed)
    return DakshinaResponse(choice=order.dakshina_tap, paid_claimed=order.dakshina_paid_claimed)
