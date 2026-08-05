"""Operations endpoints: metrics, cache state, deep health and maintenance.

These describe *this worker*. Behind more than one process each answer covers
the process that served it, which is what a scrape wants — an aggregate is the
collector's job, not the application's.

Everything here is restricted to superusers except the health report, which
orchestrators and load balancers must be able to reach without credentials.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, status

from app.core.config import Settings
from app.core.constants import CacheNamespace, HealthStatus, MaintenanceTask, Tags
from app.core.database import SessionFactory, db_manager
from app.core.dependencies import (
    CacheServiceDep,
    HealthServiceDep,
    MetricsServiceDep,
    RequestQueueServiceDep,
    SessionFactoryDep,
    SettingsDep,
    SuperuserDep,
)
from app.core.http import describe_http_policy
from app.core.redis import redis_manager
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.schemas.system import (
    CacheMetrics,
    CacheNamespaceReport,
    CachePurgeRequest,
    CachePurgeResult,
    CacheReport,
    MaintenanceRequest,
    MaintenanceResponse,
    MaintenanceTaskResult,
    MetricsResponse,
    SystemHealthReport,
)
from app.services.maintenance_service import MaintenanceService
from app.services.metrics_service import MetricsService
from app.utils.response import success_response

router = APIRouter(prefix="/system", tags=[Tags.OPERATIONS.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_FORBIDDEN: ResponseSpec = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_ADMIN_ONLY: ResponseSpec = _UNAUTHORIZED | _FORBIDDEN


@router.get(
    "/metrics",
    response_model=APIResponse[MetricsResponse],
    summary="Runtime metrics for this worker",
    description=(
        "Everything measured since this process started: request counts and "
        "durations (mean, p50, p95, p99, maximum), the slowest recent requests "
        "with their request ids, cache hit and miss rates per namespace, "
        "latency and failure counts for Groq, Tavily, Nominatim and Overpass, "
        "rate-limit rejections, streaming counts and background-task runs.\n\n"
        "Percentiles are read off fixed buckets, so a reported p95 is the upper "
        "edge of the bucket it falls into rather than an exact sample.\n\n"
        "Behind several workers each reply covers the worker that answered."
    ),
    responses=_ADMIN_ONLY,
)
async def read_metrics(
    _: SuperuserDep, recorder: MetricsServiceDep
) -> APIResponse[MetricsResponse]:
    """Return every counter this worker has collected."""
    snapshot = recorder.snapshot()
    return success_response(MetricsResponse.model_validate(snapshot), message="Metrics retrieved.")


@router.delete(
    "/metrics",
    response_model=APIResponse[MetricsResponse],
    summary="Reset the metrics counters",
    description=(
        "Clears every counter and returns the snapshot taken immediately "
        "before. Useful right after a deployment, when the numbers from the "
        "previous release would otherwise be averaged into the new one."
    ),
    responses=_ADMIN_ONLY,
)
async def reset_metrics(
    _: SuperuserDep, recorder: MetricsServiceDep
) -> APIResponse[MetricsResponse]:
    """Return the current counters, then clear them."""
    snapshot = recorder.snapshot()
    recorder.reset()
    return success_response(MetricsResponse.model_validate(snapshot), message="Metrics reset.")


@router.get(
    "/cache",
    response_model=APIResponse[CacheReport],
    summary="Cache state and effectiveness",
    description=(
        "What the cache currently holds, per namespace, alongside the hit and "
        "miss counters and the Redis connection-pool usage behind it.\n\n"
        "Entry counts come from a scan and are a snapshot rather than a live "
        "figure. A namespace reporting `error` could not be read; the cache "
        "itself keeps working, because every operation on it fails open."
    ),
    responses=_ADMIN_ONLY,
)
async def read_cache(
    _: SuperuserDep,
    cache: CacheServiceDep,
    queue: RequestQueueServiceDep,
    recorder: MetricsServiceDep,
) -> APIResponse[CacheReport]:
    """Return what is cached and how well the cache is performing."""
    stats = await cache.stats()
    report = CacheReport(
        enabled=bool(stats["enabled"]),
        default_ttl_seconds=int(stats["default_ttl_seconds"]),
        namespaces={
            name: CacheNamespaceReport.model_validate(value)
            for name, value in stats["namespaces"].items()
        },
        effectiveness=CacheMetrics.model_validate(recorder.cache_snapshot()),
        redis=await redis_manager.health(reconnect_on_failure=False),
        in_flight_requests=await queue.in_flight(),
    )
    return success_response(report, message="Cache report retrieved.")


@router.delete(
    "/cache",
    response_model=APIResponse[CachePurgeResult],
    summary="Purge cached payloads",
    description=(
        "Deletes cached application payloads, either from one namespace or "
        "from all of them.\n\n"
        "This is a blunt instrument kept for incidents — a bad deploy that "
        "cached wrong answers, say. Ordinary invalidation happens on its own "
        "when the underlying data changes, so reaching for this in normal "
        "operation usually means something upstream is not invalidating."
    ),
    responses=_ADMIN_ONLY,
)
async def purge_cache(
    payload: CachePurgeRequest, _: SuperuserDep, cache: CacheServiceDep
) -> APIResponse[CachePurgeResult]:
    """Clear one namespace, or every namespace."""
    if payload.namespace:
        removed = await cache.clear_namespace(payload.namespace)
        target = payload.namespace
    else:
        removed = sum([await cache.clear_namespace(name) for name in CacheNamespace])
        target = "all"

    return success_response(
        CachePurgeResult(removed=removed, namespace=target),
        message=f"Purged {removed} cache entr(ies).",
    )


@router.get(
    "/health",
    response_model=APIResponse[SystemHealthReport],
    summary="Deep health report",
    description=(
        "A fuller picture than `/health`: dependency status alongside the "
        "pressure the process is under — connection-pool usage for PostgreSQL "
        "and Redis, upstream latency, throughput, error counts and cache hit "
        "rate.\n\n"
        "Open deliberately, so an orchestrator can read it without holding "
        "credentials. It exposes no user data and no configuration secrets: "
        "dependency **hostnames are redacted** here, because an anonymous "
        "caller has no use for them and they name the infrastructure. An "
        "administrator reads them from `/admin/statistics/database` and "
        "`/admin/statistics/redis`.\n\n"
        "The status follows the same rule as the probes: one failing "
        "dependency is `degraded`, all of them failing is `unhealthy`. Use "
        "`/health/ready` for a readiness gate — this endpoint always answers "
        "`200` so the report itself stays readable while things are broken."
    ),
)
async def system_health(
    service: HealthServiceDep, recorder: MetricsServiceDep, config: SettingsDep
) -> APIResponse[SystemHealthReport]:
    """Return dependency health together with runtime pressure."""
    check = await service.check()
    database = await db_manager.health() if db_manager.is_connected else {"healthy": False}
    redis_report = (
        await redis_manager.health(reconnect_on_failure=False)
        if redis_manager.is_connected
        else {"healthy": False}
    )

    report = SystemHealthReport(
        status=check.status.value,
        version=config.APP_VERSION,
        environment=config.APP_ENV.value,
        uptime_seconds=check.uptime_seconds,
        components=[
            _redact(component.model_dump(mode="json")) for component in check.components
        ],
        database=_redact(database),
        redis=_redact(redis_report),
        upstreams=recorder.upstream_snapshot(),
        requests=_request_summary(recorder),
        cache=_cache_summary(recorder),
        http=describe_http_policy(config),
    )
    message = (
        "The service is healthy."
        if check.status is HealthStatus.HEALTHY
        else f"The service is {check.status.value}."
    )
    return success_response(report, message=message)


@router.post(
    "/maintenance",
    response_model=APIResponse[MaintenanceResponse],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run the housekeeping jobs",
    description=(
        "Runs the background cleanups: abandoned conversations, expired "
        "provider-cache rows, aged search history, rotated log files and "
        "orphaned uploads.\n\n"
        "By default the jobs are scheduled and the response returns "
        "immediately — they run after it has been sent, which is what makes "
        "them safe to trigger from a cron ping. Pass `wait: true` to run them "
        "inline and receive the per-job results.\n\n"
        "Each job takes a short Redis lock, so triggering this on every worker "
        "at once still does the work once. Deletes are batched, and a job that "
        "fails is reported without stopping the others."
    ),
    responses=_ADMIN_ONLY,
)
async def run_maintenance(
    payload: MaintenanceRequest,
    background: BackgroundTasks,
    _: SuperuserDep,
    session_factory: SessionFactoryDep,
    config: SettingsDep,
) -> APIResponse[MaintenanceResponse]:
    """Run the housekeeping jobs, inline or in the background."""
    tasks = list(payload.tasks) if payload.tasks else None

    if payload.wait:
        async with session_factory() as session:
            report = await MaintenanceService(session=session, config=config).run(tasks)
        return success_response(
            MaintenanceResponse(
                scheduled=False,
                removed=report.removed,
                tasks=[
                    MaintenanceTaskResult.model_validate(outcome.snapshot())
                    for outcome in report.outcomes
                ],
                failed=[outcome.task.value for outcome in report.failed],
            ),
            message=f"Maintenance completed; removed {report.removed} item(s).",
        )

    background.add_task(_run_maintenance, session_factory, tasks, config)
    return success_response(
        MaintenanceResponse(scheduled=True),
        message="Maintenance scheduled.",
    )


async def _run_maintenance(
    session_factory: SessionFactory,
    tasks: list[MaintenanceTask] | None,
    config: Settings,
) -> None:
    """Run the housekeeping jobs on a session of their own.

    A background task outlives the request, and with it the request-scoped
    session, so it opens one from the factory rather than borrowing the one the
    response was built with.

    Args:
        session_factory: Opens the session the jobs run in.
        tasks: Jobs to run, or ``None`` for all of them.
        config: Settings instance.
    """
    async with session_factory() as session:
        await MaintenanceService(session=session, config=config).run(tasks)


#: Keys stripped from the open health report. A hostname names the
#: infrastructure — the Neon endpoint, the Upstash endpoint — and an anonymous
#: caller reading a liveness report has no use for it. Administrators still see
#: them through the ``/admin/statistics/*`` routes, which require a session.
_REDACTED_HEALTH_KEYS: frozenset[str] = frozenset({"host", "hostname", "url", "dsn"})


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a health payload with infrastructure identifiers removed.

    Applied recursively so a nested ``details`` block cannot smuggle a hostname
    past the top-level filter.

    Args:
        payload: A component, database or cache health report.

    Returns:
        The same report without any key naming a host.
    """
    return {
        key: _redact(value) if isinstance(value, dict) else value
        for key, value in payload.items()
        if key not in _REDACTED_HEALTH_KEYS
    }


def _request_summary(recorder: MetricsService) -> dict[str, object]:
    """Return the throughput and error figures for the health report."""
    snapshot = recorder.request_snapshot()
    return {
        "total": snapshot["total"],
        "per_second": snapshot["per_second"],
        "client_errors": snapshot["client_errors"],
        "server_errors": snapshot["server_errors"],
        "slow": snapshot["slow"],
        "duration": snapshot["duration"],
    }


def _cache_summary(recorder: MetricsService) -> dict[str, object]:
    """Return the cache effectiveness figures for the health report."""
    snapshot = recorder.cache_snapshot()
    return {
        "hits": snapshot["hits"],
        "misses": snapshot["misses"],
        "hit_rate": snapshot["hit_rate"],
        "miss_rate": snapshot["miss_rate"],
        "errors": snapshot["errors"],
    }
