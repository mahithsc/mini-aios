"""Composition root for the device HTTP API."""

from fastapi import APIRouter

from .artifacts import router as artifacts_router
from .attachments import router as attachments_router
from .health import router as health_router
from .transcriptions import router as transcriptions_router
from .updater import router as updater_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(attachments_router)
api_router.include_router(transcriptions_router)
api_router.include_router(artifacts_router)
api_router.include_router(updater_router)

__all__ = ["api_router"]
