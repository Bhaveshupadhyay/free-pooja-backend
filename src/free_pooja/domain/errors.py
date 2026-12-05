"""Domain errors. Services raise these; the API layer maps them to HTTP responses.

Keeping HTTP out of the domain means the same services can be driven by a worker,
a CLI or a WhatsApp webhook later without change.
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    code: str = "domain_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(DomainError):
    code = "not_found"


class AccessDeniedError(DomainError):
    code = "access_denied"


class InvalidStateError(DomainError):
    code = "invalid_state"


class ValidationFailedError(DomainError):
    code = "validation_failed"


class RateLimitedError(DomainError):
    code = "rate_limited"


class CaptchaFailedError(DomainError):
    code = "captcha_failed"


class PayloadTooLargeError(DomainError):
    code = "payload_too_large"


class UnsupportedMediaTypeError(DomainError):
    code = "unsupported_media_type"


class StorageError(DomainError):
    code = "storage_error"


class ShortCodeTakenError(Exception):
    """Raised by OrderRepository.add when another order won the race for the short code."""


class DuplicateIdempotencyKeyError(Exception):
    """Raised by OrderRepository.add when a concurrent request used the same Idempotency-Key."""
