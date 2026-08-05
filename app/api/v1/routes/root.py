"""Root endpoint describing the API surface."""

from __future__ import annotations

from fastapi import APIRouter

from app.core.constants import Tags
from app.core.dependencies import HealthServiceDep
from app.schemas.health import ServiceInfo
from app.schemas.response import APIResponse
from app.utils.response import success_response

router = APIRouter(tags=[Tags.SYSTEM.value])


@router.get(
    "",
    response_model=APIResponse[ServiceInfo],
    summary="API root",
    description="Returns the service identity and the entrypoints available on this API version.",
)
async def api_root(service: HealthServiceDep) -> APIResponse[ServiceInfo]:
    """Return service identity and useful entrypoints."""
    return success_response(service.service_info(), message="Queryly API v1.")
