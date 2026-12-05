"""Object storage adapters for the voice clips (and, later, the assembled recordings).

Production uses Cloudflare R2 (S3 API, no egress fees) or Supabase Storage; the local
and in-memory adapters are for development and tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from free_pooja.domain.errors import StorageError


class LocalFileStorage:
    """Writes to a folder on disk. For local development only."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise StorageError("Invalid storage key.")
        return path

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)

    async def delete(self, key: str) -> None:
        path = self._path(key)
        await asyncio.to_thread(path.unlink, missing_ok=True)


class SupabaseStorage:
    """Supabase Storage over its REST API, authenticated with the service-role key.

    The bucket must be private: clips are personal data and are only read by our workers.
    """

    def __init__(self, client: httpx.AsyncClient, base_url: str, service_key: str, bucket: str):
        self._client = client
        # Upload: POST {bucket_url}/{key}. Delete: DELETE {bucket_url} {"prefixes": [key]}.
        self._base = f"{base_url.rstrip('/')}/storage/v1/object/{bucket}"
        self._headers = {"Authorization": f"Bearer {service_key}", "apikey": service_key}

    def _url(self, key: str) -> str:
        return f"{self._base}/{quote(key)}"

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            response = await self._client.post(
                self._url(key),
                content=data,
                headers={**self._headers, "Content-Type": content_type, "x-upsert": "true"},
            )
        except httpx.HTTPError as exc:
            raise StorageError("Could not reach object storage.") from exc
        # Only a 2xx means the bytes are stored (a 3xx is not followed and wrote nothing).
        if not response.is_success:
            raise StorageError(
                "Object storage rejected the upload.",
                details={"status": response.status_code},
            )

    async def delete(self, key: str) -> None:
        try:
            response = await self._client.request(
                "DELETE", self._base, json={"prefixes": [key]}, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise StorageError("Could not reach object storage.") from exc
        # A key that's already gone is not an error: the bucket endpoint returns 200 with
        # an empty list. Anything but 2xx (a 3xx isn't followed; a missing bucket) is.
        if not response.is_success:
            raise StorageError(
                "Could not delete the object.", details={"status": response.status_code}
            )


def sigv4_headers(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    payload_sha256: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    service: str = "s3",
    now: datetime,
) -> dict[str, str]:
    """AWS Signature Version 4 for one request; returns the headers to send.

    `headers` are extra headers to sign (e.g. Content-Type, Range). Host,
    x-amz-date and x-amz-content-sha256 are added. The URL path must already be
    percent-encoded the way it will be sent (S3 does not encode it again).
    """
    parts = urlsplit(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    signed = {k.lower(): " ".join(v.split()) for k, v in headers.items()}
    signed["host"] = parts.netloc
    signed["x-amz-date"] = amz_date
    signed["x-amz-content-sha256"] = payload_sha256
    names = sorted(signed)
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
        for k, v in sorted(
            tuple(pair.split("=", 1)) if "=" in pair else (pair, "")
            for pair in parts.query.split("&")
            if pair
        )
    )
    canonical_request = "\n".join(
        [
            method,
            parts.path or "/",
            canonical_query,
            "".join(f"{n}:{signed[n]}\n" for n in names),
            ";".join(names),
            payload_sha256,
        ]
    )
    scope = f"{date}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode()).hexdigest(),
        ]
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    key = _hmac(f"AWS4{secret_access_key}".encode(), date)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        **{k: v for k, v in headers.items()},
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_sha256,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key_id}/{scope}, "
            f"SignedHeaders={';'.join(names)}, Signature={signature}"
        ),
    }


class R2Storage:
    """Cloudflare R2 through its S3-compatible API, with an R2 API token's access key.

    The bucket stays private (no public access, no r2.dev URL): clips are personal
    data and are only read by our workers.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        account_id: str,
        access_key_id: str,
        secret_access_key: str,
        bucket: str,
        *,
        endpoint: str | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        base = endpoint or f"https://{account_id}.r2.cloudflarestorage.com"
        self._base = f"{base.rstrip('/')}/{bucket}"
        self._key_id = access_key_id
        self._secret = secret_access_key
        self._clock = clock

    def _url(self, key: str) -> str:
        return f"{self._base}/{quote(key, safe='/-_.~')}"

    async def _send(
        self, method: str, key: str, data: bytes = b"", headers: dict[str, str] | None = None
    ) -> httpx.Response:
        url = self._url(key)
        signed = sigv4_headers(
            method=method,
            url=url,
            headers=headers or {},
            payload_sha256=hashlib.sha256(data).hexdigest(),
            access_key_id=self._key_id,
            secret_access_key=self._secret,
            region="auto",
            now=self._clock(),
        )
        try:
            return await self._client.request(method, url, content=data, headers=signed)
        except httpx.HTTPError as exc:
            raise StorageError("Could not reach object storage.") from exc

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        response = await self._send("PUT", key, data, {"Content-Type": content_type})
        if not response.is_success:
            raise StorageError(
                "Object storage rejected the upload.", details={"status": response.status_code}
            )

    async def delete(self, key: str) -> None:
        # S3 DELETE returns 204 whether or not the key existed.
        response = await self._send("DELETE", key)
        if not response.is_success:
            raise StorageError(
                "Could not delete the object.", details={"status": response.status_code}
            )


class InMemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
