"""Application factory. Run with: uv run uvicorn free_pooja.main:app --reload"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from free_pooja.api.errors import register_error_handlers
from free_pooja.api.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    UnhandledErrorMiddleware,
)
from free_pooja.api.v1.router import api_router
from free_pooja.api.v1.routes import health
from free_pooja.container import Container, build_container
from free_pooja.core.config import Settings, get_settings
from free_pooja.core.logging import configure_logging

ContainerFactory = Callable[[Settings], Container]


def create_app(
    settings: Settings | None = None,
    container_factory: ContainerFactory = build_container,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = container_factory(settings)
        app.state.container = container
        try:
            yield
        finally:
            await container.aclose()

    app = FastAPI(
        title="Free Pooja API",
        version="0.1.0",
        description="Orders, voice-slot uploads and funnel events for the personalised sankalp.",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    # The last one added runs outermost. Order, outside in: request id -> CORS -> body
    # limit -> gzip -> unhandled errors -> app. So every error response, 500s included,
    # carries CORS headers and the request id.
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=_max_request_bytes(settings))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type", "X-Order-Token", "X-Request-ID", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After"],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware)

    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(api_router, prefix=settings.api_prefix)
    return app


def _max_request_bytes(settings: Settings) -> int:
    # The largest legitimate body is one clip plus its multipart framing and form fields.
    return settings.max_upload_bytes + 64 * 1024


app = create_app()
