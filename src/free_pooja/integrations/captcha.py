"""Bot protection on the order form (design 7.2)."""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


class NoopCaptchaVerifier:
    """Used when no Turnstile secret is configured (local development)."""

    async def verify(self, token: str | None, remote_ip: str | None) -> bool:
        return True


class TurnstileVerifier:
    def __init__(self, client: httpx.AsyncClient, secret_key: str) -> None:
        self._client = client
        self._secret = secret_key

    async def verify(self, token: str | None, remote_ip: str | None) -> bool:
        if not token:
            return False
        data = {"secret": self._secret, "response": token}
        if remote_ip:
            data["remoteip"] = remote_ip
        try:
            response = await self._client.post(TURNSTILE_VERIFY_URL, data=data, timeout=5.0)
            response.raise_for_status()
        except httpx.HTTPError:
            # Fail closed: a bot wave during a Cloudflare blip shouldn't get through.
            logger.warning("turnstile verification request failed", exc_info=True)
            return False
        try:
            payload = response.json()
        except ValueError, RecursionError:  # RecursionError: absurdly nested JSON
            logger.warning("turnstile returned invalid JSON")
            return False
        success = payload.get("success") if isinstance(payload, dict) else None
        if not isinstance(success, bool):
            logger.warning("turnstile returned an unexpected response")
            return False
        return success
