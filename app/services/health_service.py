"""Health, version and service-information reporting."""

from __future__ import annotations

import platform
import time
from typing import Any, Final

from app.core.constants import ComponentName, HealthStatus
from app.core.database import db_manager
from app.core.logging import get_logger
from app.core.redis import redis_manager
from app.schemas.health import (
    ComponentHealth,
    DependencyReport,
    DependencyStatus,
    HealthCheck,
    ServiceInfo,
    VersionInfo,
)
from app.services.base import BaseService
from app.services.groq_service import get_groq_service
from app.services.nominatim_service import get_nominatim_service
from app.services.overpass_service import get_overpass_service
from app.services.tavily_service import get_tavily_service
from app.utils.datetime_utils import utc_now

log = get_logger(__name__)

#: Monotonic timestamp captured when the module is first imported.
_PROCESS_START: Final[float] = time.monotonic()

_SERVICE_DESCRIPTION: Final[str] = "Queryly — AI-powered search platform API."

#: The most recent report, keyed by whether dependencies were probed.
_REPORTS: dict[bool, tuple[float, HealthCheck]] = {}


class HealthService(BaseService):
    """Aggregates the health of the application and its dependencies.

    Reports are cached for a few seconds. A load balancer polling every second
    across a dozen workers would otherwise turn a health check into its own
    source of load on PostgreSQL and Redis — while telling nobody anything they
    did not already know a second ago.
    """

    async def check(self, *, include_dependencies: bool = True) -> HealthCheck:
        """Build the aggregate health report.

        Args:
            include_dependencies: When ``False`` only the application itself is
                probed, which keeps liveness checks cheap.

        Returns:
            The populated :class:`~app.schemas.health.HealthCheck`.
        """
        if (cached := self._cached_report(include_dependencies)) is not None:
            return cached

        components: list[ComponentHealth] = [self._application_component()]

        if include_dependencies:
            components.append(await self._database_component())
            components.append(await self._redis_component())

        return self._remember(
            include_dependencies,
            HealthCheck(
                status=self._aggregate_status(components),
                app_name=self.settings.APP_NAME,
                version=self.settings.APP_VERSION,
                environment=self.settings.APP_ENV.value,
                uptime_seconds=self.uptime_seconds(),
                components=components,
            ),
        )

    def _cached_report(self, include_dependencies: bool) -> HealthCheck | None:
        """Return a recent report, or ``None`` when the window has passed.

        The cache is in-process on purpose: a health report describes *this*
        worker, so sharing one through Redis would report someone else's state —
        and would fail exactly when Redis is the thing that is broken.
        """
        entry = _REPORTS.get(include_dependencies)
        if entry is None:
            return None
        cached_at, report = entry
        if time.monotonic() - cached_at > self.settings.HEALTH_CACHE_TTL_SECONDS:
            return None
        return report.model_copy(update={"uptime_seconds": self.uptime_seconds()})

    def _remember(self, include_dependencies: bool, report: HealthCheck) -> HealthCheck:
        """Store a fresh report and return it unchanged."""
        _REPORTS[include_dependencies] = (time.monotonic(), report)
        return report

    def version(self) -> VersionInfo:
        """Return build and runtime version metadata."""
        return VersionInfo(
            app_name=self.settings.APP_NAME,
            version=self.settings.APP_VERSION,
            api_version="v1",
            environment=self.settings.APP_ENV.value,
            python_version=platform.python_version(),
        )

    def service_info(self) -> ServiceInfo:
        """Return the service description exposed by the root endpoint."""
        return ServiceInfo(
            app_name=self.settings.APP_NAME,
            version=self.settings.APP_VERSION,
            environment=self.settings.APP_ENV.value,
            description=_SERVICE_DESCRIPTION,
            docs_url=self.settings.docs_url,
            health_url=f"{self.settings.API_V1_PREFIX}/health",
        )

    async def dependencies(self) -> DependencyReport:
        """Probe everything the platform depends on.

        Dependencies are split by what their absence costs. PostgreSQL and
        Redis are *required*: without them the service cannot answer. The four
        providers are *optional* — a deployment with no Groq key still serves
        accounts and history, and a deployment that cannot reach Overpass still
        answers questions, just without places. That distinction is what makes
        the aggregate status meaningful.

        Returns:
            Every dependency's configuration, health and latency.
        """
        required = [await self._datastore_status(), await self._cache_status()]
        optional = [
            await self._provider_status(
                get_groq_service(), name="groq", kind="ai", configured=self.settings.ai_enabled
            ),
            await self._provider_status(
                get_tavily_service(),
                name="tavily",
                kind="search",
                configured=self.settings.search_enabled,
            ),
            await self._provider_status(
                get_nominatim_service(),
                name="nominatim",
                kind="maps",
                configured=self.settings.maps_enabled,
            ),
            await self._provider_status(
                get_overpass_service(),
                name="overpass",
                kind="maps",
                configured=self.settings.maps_enabled,
            ),
        ]

        failing_required = [item for item in required if not item.healthy]
        degraded_optional = [item for item in optional if item.configured and not item.healthy]
        if len(failing_required) == len(required):
            status = HealthStatus.UNHEALTHY
        elif failing_required or degraded_optional:
            status = HealthStatus.DEGRADED
        else:
            status = HealthStatus.HEALTHY

        return DependencyReport(
            status=status, checked_at=utc_now(), required=required, optional=optional
        )

    async def _datastore_status(self) -> DependencyStatus:
        """Probe PostgreSQL."""
        report = await db_manager.health() if db_manager.is_connected else {"healthy": False}
        return DependencyStatus(
            name=ComponentName.DATABASE.value,
            kind="datastore",
            configured=True,
            healthy=bool(report.get("healthy")),
            latency_ms=report.get("latency_ms"),
            endpoint=self.settings.database_host,
            details={"pool": report.get("pool", {})},
        )

    async def _cache_status(self) -> DependencyStatus:
        """Probe Redis."""
        report = (
            await redis_manager.health(reconnect_on_failure=False)
            if redis_manager.is_connected
            else {"healthy": False}
        )
        return DependencyStatus(
            name=ComponentName.REDIS.value,
            kind="datastore",
            configured=True,
            healthy=bool(report.get("healthy")),
            latency_ms=report.get("latency_ms"),
            endpoint=self.settings.redis_host,
            details={
                "pool": report.get("pool", {}),
                "reconnects": report.get("reconnects", 0),
            },
        )

    @staticmethod
    async def _provider_status(
        provider: Any, *, name: str, kind: str, configured: bool
    ) -> DependencyStatus:
        """Probe one upstream provider.

        An unconfigured provider is reported as such without being called: a
        deployment that deliberately runs without web search should not see a
        failing probe every time someone opens the status page.

        Args:
            provider: The client to probe.
            name: Dependency name.
            kind: What sort of dependency it is.
            configured: Whether this deployment has what it needs to use it.

        Returns:
            The dependency's status.
        """
        if not configured:
            return DependencyStatus(
                name=name, kind=kind, configured=False, healthy=False, details={}
            )

        try:
            report = await provider.health()
        except Exception as exc:
            # A status page that itself fails is worse than a red row on it.
            log.warning("Probing {} failed: {}", name, type(exc).__name__)
            return DependencyStatus(
                name=name,
                kind=kind,
                configured=True,
                healthy=False,
                details={"error": type(exc).__name__},
            )

        return DependencyStatus(
            name=name,
            kind=kind,
            configured=True,
            healthy=bool(report.pop("healthy", False)),
            latency_ms=report.pop("latency_ms", None),
            endpoint=report.pop("endpoint", None) or report.pop("base_url", None),
            details=report,
        )

    @staticmethod
    def uptime_seconds() -> float:
        """Return the number of seconds elapsed since process start."""
        return round(time.monotonic() - _PROCESS_START, 3)

    # ------------------------------------------------------------------
    # Components
    # ------------------------------------------------------------------
    def _application_component(self) -> ComponentHealth:
        """Return the always-healthy application component report."""
        return ComponentHealth(
            name=ComponentName.APPLICATION.value,
            status=HealthStatus.HEALTHY,
            latency_ms=0.0,
            details={
                "environment": self.settings.APP_ENV.value,
                "debug": self.settings.DEBUG,
                "uptime_seconds": self.uptime_seconds(),
            },
        )

    async def _database_component(self) -> ComponentHealth:
        """Probe PostgreSQL and return its component report."""
        if not db_manager.is_connected:
            return self._unavailable(ComponentName.DATABASE, "Engine is not initialised.")
        return self._from_report(ComponentName.DATABASE, await db_manager.health())

    async def _redis_component(self) -> ComponentHealth:
        """Probe Redis and return its component report."""
        if not redis_manager.is_connected:
            return self._unavailable(ComponentName.REDIS, "Client is not initialised.")
        return self._from_report(ComponentName.REDIS, await redis_manager.health())

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _from_report(component: ComponentName, report: dict[str, Any]) -> ComponentHealth:
        """Convert a manager health report into a component schema."""
        healthy = bool(report.pop("healthy", False))
        latency = report.pop("latency_ms", None)
        return ComponentHealth(
            name=component.value,
            status=HealthStatus.HEALTHY if healthy else HealthStatus.UNHEALTHY,
            latency_ms=latency,
            details=report,
        )

    @staticmethod
    def _unavailable(component: ComponentName, reason: str) -> ComponentHealth:
        """Return an unhealthy component report for an uninitialised resource."""
        return ComponentHealth(
            name=component.value,
            status=HealthStatus.UNHEALTHY,
            latency_ms=None,
            details={"reason": reason},
        )

    @staticmethod
    def _aggregate_status(components: list[ComponentHealth]) -> HealthStatus:
        """Fold per-component statuses into a single service status.

        The service is ``unhealthy`` only when every component fails; a partial
        failure is reported as ``degraded`` so that load balancers can keep
        serving cached or read-only traffic.
        """
        failing = [c for c in components if c.status is not HealthStatus.HEALTHY]
        if not failing:
            return HealthStatus.HEALTHY
        return HealthStatus.UNHEALTHY if len(failing) == len(components) else HealthStatus.DEGRADED


__all__ = ["HealthService"]
