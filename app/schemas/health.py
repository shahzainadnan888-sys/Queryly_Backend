"""Schemas describing health, version and service metadata payloads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.core.constants import HealthStatus
from app.schemas.common import BaseSchema
from app.utils.datetime_utils import utc_now


class ComponentHealth(BaseSchema):
    """Health report for a single infrastructure component."""

    name: str = Field(description="Component identifier, e.g. ``database``.")
    status: HealthStatus = Field(description="Component health status.")
    latency_ms: float | None = Field(
        default=None, description="Round-trip latency of the probe in milliseconds."
    )
    details: dict[str, Any] = Field(
        default_factory=dict, description="Component-specific diagnostic details."
    )


class HealthCheck(BaseSchema):
    """Aggregate health report for the service and its dependencies."""

    status: HealthStatus = Field(description="Overall service health status.")
    app_name: str = Field(description="Application name.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Deployment environment.")
    uptime_seconds: float = Field(description="Seconds elapsed since process startup.")
    timestamp: datetime = Field(default_factory=utc_now, description="Report generation time.")
    components: list[ComponentHealth] = Field(
        default_factory=list, description="Per-component health reports."
    )


class LivenessCheck(BaseSchema):
    """Minimal liveness payload used by orchestrator probes."""

    status: HealthStatus = Field(
        default=HealthStatus.HEALTHY, description="Always ``healthy`` when the process responds."
    )
    timestamp: datetime = Field(default_factory=utc_now, description="Probe time in UTC.")


class VersionInfo(BaseSchema):
    """Build and runtime version metadata."""

    app_name: str = Field(description="Application name.")
    version: str = Field(description="Application version.")
    api_version: str = Field(description="Currently served API version.")
    environment: str = Field(description="Deployment environment.")
    python_version: str = Field(description="Interpreter version running the service.")


class ServiceInfo(BaseSchema):
    """Root endpoint payload describing the service and its entrypoints."""

    app_name: str = Field(description="Application name.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Deployment environment.")
    description: str = Field(description="Short service description.")
    docs_url: str | None = Field(default=None, description="Swagger UI path, if enabled.")
    health_url: str = Field(description="Path of the aggregate health endpoint.")


class DependencyStatus(BaseSchema):
    """The state of one thing the platform depends on."""

    name: str = Field(description="Dependency name, such as `groq` or `overpass`.")
    kind: str = Field(description="What it is: `datastore`, `ai`, `search` or `maps`.")
    configured: bool = Field(
        description="Whether this deployment has what it needs to use the dependency."
    )
    healthy: bool = Field(description="Whether it answered a probe.")
    latency_ms: float | None = Field(default=None, description="Probe latency, in milliseconds.")
    endpoint: str | None = Field(default=None, description="Host or base URL, without credentials.")
    details: dict[str, Any] = Field(
        default_factory=dict, description="Provider-specific fields, never including secrets."
    )


class DependencyReport(BaseSchema):
    """Every dependency, and whether the platform can work without them."""

    status: HealthStatus = Field(description="Aggregate status across the dependencies.")
    checked_at: datetime = Field(description="When the probes ran, in UTC.")
    required: list[DependencyStatus] = Field(
        default_factory=list,
        description="Dependencies the service cannot serve without: PostgreSQL and Redis.",
    )
    optional: list[DependencyStatus] = Field(
        default_factory=list,
        description=(
            "Dependencies whose absence degrades a feature rather than the "
            "service: Groq, Tavily, Nominatim and Overpass."
        ),
    )


__all__ = [
    "ComponentHealth",
    "DependencyReport",
    "DependencyStatus",
    "HealthCheck",
    "LivenessCheck",
    "ServiceInfo",
    "VersionInfo",
]
