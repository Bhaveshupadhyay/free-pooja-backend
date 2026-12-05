"""Object storage adapters for the voice clips (and, later, the assembled recordings).

Add an S3/R2 adapter here when moving off Supabase Storage; nothing else changes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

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


class InMemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
