"""Map domain errors to a consistent JSON error envelope:

{"error": {"code": "...", "message": "...", "details": {...}, "request_id": "..."}}
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from free_pooja.core.logging import request_id_var
from free_pooja.domain import errors as e

logger = logging.getLogger(__name__)

_STATUS_BY_ERROR: dict[type[e.DomainError], int] = {
    e.NotFoundError: status.HTTP_404_NOT_FOUND,
    e.AccessDeniedError: status.HTTP_403_FORBIDDEN,
    e.InvalidStateError: status.HTTP_409_CONFLICT,
    e.ValidationFailedError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    e.RateLimitedError: status.HTTP_429_TOO_MANY_REQUESTS,
    e.CaptchaFailedError: status.HTTP_400_BAD_REQUEST,
    e.PayloadTooLargeError: status.HTTP_413_CONTENT_TOO_LARGE,
    e.UnsupportedMediaTypeError: status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    e.StorageError: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def error_body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id_var.get(),
        }
    }


async def _domain_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, e.DomainError)
    status_code = next(
        (code for cls, code in _STATUS_BY_ERROR.items() if isinstance(exc, cls)),
        status.HTTP_400_BAD_REQUEST,
    )
    headers = {}
    if isinstance(exc, e.RateLimitedError) and "retry_after_s" in exc.details:
        headers["Retry-After"] = str(exc.details["retry_after_s"])
    if status_code >= 500:
        logger.error("domain error: %s", exc.message, extra={"code": exc.code})
    return JSONResponse(
        error_body(exc.code, exc.message, exc.details), status_code=status_code, headers=headers
    )


async def _validation_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Strip the submitted values: they may contain personal data.
    issues = [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg"), "type": err.get("type")}
        for err in exc.errors()
    ]
    return JSONResponse(
        error_body("validation_failed", "Some fields are invalid.", {"issues": issues}),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    return JSONResponse(
        error_body(f"http_{exc.status_code}", str(exc.detail)),
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error", exc_info=exc)
    return JSONResponse(
        error_body("internal_error", "Something went wrong. Please try again."),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(e.DomainError, _domain_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unhandled)
