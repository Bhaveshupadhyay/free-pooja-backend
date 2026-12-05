from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from free_pooja.api.deps import ContainerDep

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/healthz", summary="Liveness: the process is up")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", summary="Readiness: the database is reachable")
async def readyz(container: ContainerDep) -> JSONResponse:
    try:
        await container.db_health_check()
    except Exception:
        logger.warning("readiness check failed", exc_info=True)
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "up"})
