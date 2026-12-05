from __future__ import annotations

from fastapi import APIRouter, status

from free_pooja.api.deps import (
    ClientContextDep,
    EventServiceDep,
    OptionalOrderToken,
    SettingsDep,
    SiteConfigServiceDep,
)
from free_pooja.api.v1.schemas import (
    PublicConfigResponse,
    TrackEventsRequest,
    TrackEventsResponse,
    UpiConfig,
)
from free_pooja.services.events import ClientEvent

router = APIRouter(tags=["site"])


@router.get("/config", response_model=PublicConfigResponse, summary="Public settings for the site")
async def public_config(
    settings: SettingsDep, site_config: SiteConfigServiceDep
) -> PublicConfigResponse:
    # The payee can be changed in the site_settings table; the rest comes from .env.
    payee = await site_config.upi_payee()
    return PublicConfigResponse(
        whatsapp_number=settings.whatsapp_number,
        upi=UpiConfig(
            payee_address=payee.payee_address,
            payee_name=payee.payee_name,
            qr_payload=payee.qr_payload,
        ),
        dakshina_amounts=settings.dakshina_amounts,
        turnstile_site_key=settings.turnstile_site_key or None,
        max_upload_bytes=settings.max_upload_bytes,
        asset_version=settings.asset_version,
        media_base_url=settings.media_base_url or None,
    )


@router.post(
    "/events",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=TrackEventsResponse,
    summary="Funnel events (landing, mic allowed, stop reached, wa.me opened...)",
)
async def track_events(
    body: TrackEventsRequest,
    service: EventServiceDep,
    client: ClientContextDep,
    token: OptionalOrderToken = None,
) -> TrackEventsResponse:
    accepted = await service.track(
        [ClientEvent(name=e.name, detail=e.detail, at=e.at, id=e.id) for e in body.events],
        session_id=body.session_id,
        order_id=body.order_id,
        token=token,
        client_ip=client.ip,
    )
    return TrackEventsResponse(accepted=accepted)
