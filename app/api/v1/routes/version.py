"""Version and build metadata endpoint."""

from __future__ import annotations

from fastapi import APIRouter

from app.core.constants import Tags
from app.core.dependencies import HealthServiceDep
from app.schemas.health import VersionInfo
from app.schemas.response import APIResponse
from app.utils.response import success_response

router = APIRouter(prefix="/version", tags=[Tags.META.value])


@router.get(
    "",
    response_model=APIResponse[VersionInfo],
    summary="Version information",
    description="Returns the application version, the served API version and runtime metadata.",
)
async def get_version(service: HealthServiceDep) -> APIResponse[VersionInfo]:
    """Return build and runtime version metadata."""
    return success_response(service.version(), message="Version information retrieved.")
