"""FastAPI dependency providers. Routes declare what they need; the container supplies it.

Tests swap the whole container (see tests/conftest.py) or override single providers with
`app.dependency_overrides`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request

from free_pooja.container import Container
from free_pooja.core.config import Settings
from free_pooja.services.events import EventService
from free_pooja.services.orders import ClientContext, OrderService
from free_pooja.services.recordings import RecordingService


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


def get_client_ip(
    request: Request, settings: Annotated[Settings, Depends(get_settings_dep)]
) -> str | None:
    if settings.client_ip_header:
        forwarded = request.headers.get(settings.client_ip_header)
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def get_client_context(client_ip: Annotated[str | None, Depends(get_client_ip)]) -> ClientContext:
    return ClientContext(ip=client_ip)


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]
RecordingServiceDep = Annotated[RecordingService, Depends(get_recording_service)]
EventServiceDep = Annotated[EventService, Depends(get_event_service)]
ClientContextDep = Annotated[ClientContext, Depends(get_client_context)]
OrderToken = Annotated[
    str,
    Header(
        alias="X-Order-Token",
        min_length=16,
        max_length=128,
        description="The access_token returned when the order was created.",
    ),
]
OptionalOrderToken = Annotated[str | None, Header(alias="X-Order-Token", max_length=128)]
