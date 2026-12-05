"""FastAPI dependency providers. Routes declare what they need; the container supplies it.

Tests swap the whole container (see tests/conftest.py) or override single providers with
`app.dependency_overrides`.
"""

from __future__ import annotations

from ipaddress import IPv4Network, IPv6Network, ip_address
from typing import Annotated

from fastapi import Depends, Header, Request

from free_pooja.container import Container
from free_pooja.core.config import Settings
from free_pooja.services.events import EventService
from free_pooja.services.orders import ClientContext, OrderService
from free_pooja.services.recordings import RecordingService
from free_pooja.services.site_config import SiteConfigService


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


def get_settings_dep(container: ContainerDep) -> Settings:
    return container.settings


def get_order_service(container: ContainerDep) -> OrderService:
    return container.order_service()


def get_recording_service(container: ContainerDep) -> RecordingService:
    return container.recording_service()


def get_event_service(container: ContainerDep) -> EventService:
    return container.event_service()


def get_site_config_service(container: ContainerDep) -> SiteConfigService:
    return container.site_config_service()


def _is_trusted(host: str, proxies: list[IPv4Network | IPv6Network]) -> bool:
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in proxies)


def get_client_ip(
    request: Request, settings: Annotated[Settings, Depends(get_settings_dep)]
) -> str | None:
    """The address rate limits are keyed on.

    A forwarded-IP header is believed only when the socket peer is one of our own
    proxies; a caller that reaches the API directly can't choose its identity. For a
    list header (X-Forwarded-For), the right-most address that is not a trusted proxy is
    the client: entries to its left were written by the caller and can be forged.
    """
    peer = request.client.host if request.client else None
    if not peer or not settings.client_ip_header:
        return peer
    if not _is_trusted(peer, settings.trusted_proxies):
        return peer
    header = request.headers.get(settings.client_ip_header)
    if not header:
        return peer
    hops = [hop.strip() for hop in header.split(",") if hop.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop, settings.trusted_proxies):
            return hop
    return hops[0] if hops else peer


def get_client_context(client_ip: Annotated[str | None, Depends(get_client_ip)]) -> ClientContext:
    return ClientContext(ip=client_ip)


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]
RecordingServiceDep = Annotated[RecordingService, Depends(get_recording_service)]
EventServiceDep = Annotated[EventService, Depends(get_event_service)]
SiteConfigServiceDep = Annotated[SiteConfigService, Depends(get_site_config_service)]
ClientContextDep = Annotated[ClientContext, Depends(get_client_context)]
# No length rules here: any wrong token, short or long, gets the same 404 from the
# access check, so the API never hints at what a valid token looks like.
OrderToken = Annotated[
    str,
    Header(
        alias="X-Order-Token",
        description="The access_token returned when the order was created.",
    ),
]
OptionalOrderToken = Annotated[str | None, Header(alias="X-Order-Token")]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        min_length=16,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="Random per form submission; a retry with the same key returns the "
        "same order instead of creating another.",
    ),
]
