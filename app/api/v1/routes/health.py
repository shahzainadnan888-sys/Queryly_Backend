"""Health, liveness and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.core.constants import HealthStatus, Tags
from app.core.dependencies import HealthServiceDep
from app.schemas.health import DependencyReport, HealthCheck, LivenessCheck
from app.schemas.response import APIResponse, ErrorResponse
from app.utils.response import success_response

router = APIRouter(prefix="/health", tags=[Tags.HEALTH.value])


@router.get(
    "",
    response_model=APIResponse[HealthCheck],
    summary="Aggregate health check",
    description=(
        "Reports the health of the application, the PostgreSQL database and "
        "the Redis cache. Returns `503` when every probed component fails."
    ),
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse}},
)
async def health_check(service: HealthServiceDep, response: Response) -> APIResponse[HealthCheck]:
    """Return the aggregate health report for the service."""
    report = await service.check()
    if report.status is HealthStatus.UNHEALTHY:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return success_response(report, message=f"Service is {report.status.value}.")


@router.get(
    "/live",
    response_model=APIResponse[LivenessCheck],
    summary="Liveness probe",
    description="Cheap probe answering as long as the process can serve requests.",
)
async def liveness_check() -> APIResponse[LivenessCheck]:
    """Return a liveness confirmation without touching any dependency."""
    return success_response(LivenessCheck(), message="Service is alive.")


@router.get(
    "/ready",
    response_model=APIResponse[HealthCheck],
    summary="Readiness probe",
    description=(
        "Verifies that every downstream dependency is reachable. Returns `503` "
        "while any component is unhealthy so traffic is withheld."
    ),
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse}},
)
async def readiness_check(
    service: HealthServiceDep, response: Response
) -> APIResponse[HealthCheck]:
    """Return the readiness report, failing on any unhealthy dependency."""
    report = await service.check()
    ready = report.status is HealthStatus.HEALTHY
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return success_response(
        report, message="Service is ready." if ready else "Service is not ready."
    )


@router.get(
    "/dependencies",
    response_model=APIResponse[DependencyReport],
    summary="Dependency status",
    description=(
        "Probes everything the platform depends on and reports each one's "
        "configuration, health and latency.\n\n"
        "Dependencies are split by what their absence costs. **Required** — "
        "PostgreSQL and Redis — are the ones without which the service cannot "
        "answer. **Optional** — Groq, Tavily, Nominatim and Overpass — degrade "
        "a feature rather than the service: a deployment with no search key "
        "still serves accounts and history, and one that cannot reach Overpass "
        "still answers questions, just without places.\n\n"
        "A provider this deployment has not configured is reported as "
        "`configured: false` and is **not** probed — nobody needs a failing "
        "check for a feature they deliberately turned off. Nothing here "
        "returns credentials, and the endpoint always answers `200` so the "
        "report stays readable while things are broken."
    ),
)
async def dependency_status(service: HealthServiceDep) -> APIResponse[DependencyReport]:
    """Return the status of every dependency, required and optional."""
    report = await service.dependencies()
    return success_response(report, message=f"Dependencies are {report.status.value}.")
