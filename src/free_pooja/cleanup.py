"""Entry point for the storage sweep: `python -m free_pooja.cleanup`.

Builds the same container as the API (so it uses the configured database and storage),
drains the storage_cleanup queue once and exits non-zero if any delete failed.
"""

from __future__ import annotations

import asyncio
import sys

from free_pooja.container import build_container
from free_pooja.core.config import get_settings
from free_pooja.core.logging import configure_logging


async def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    container = build_container(settings)
    try:
        result = await container.storage_cleanup_service().sweep()
    finally:
        await container.aclose()
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
