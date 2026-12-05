from __future__ import annotations

from fastapi import APIRouter

from free_pooja.api.v1.routes import misc, orders

api_router = APIRouter()
api_router.include_router(orders.router)
api_router.include_router(misc.router)
