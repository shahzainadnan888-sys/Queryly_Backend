"""Contracts for the operations endpoints.

The payloads are deliberately loose where the shape is a free-form measurement
(``dict[str, Any]`` for per-endpoint counters, which are keyed by route) and
strict where a client makes a decision from the value (statuses, totals, hit
rates). Locking down the measurement shapes would mean editing a schema every
time a route is added.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.core.constants import MaintenanceTask
from app.schemas.common import BaseSchema


class RequestMetrics(BaseSchema):
    """HTTP traffic seen by this worker since it started."""

    total: int = Field(description="Requests handled.")
    per_second: float = Field(description="Mean requests per second since startup.")
    client_errors: int = Field(description="Responses in the 4xx range.")
    server_errors: int = Field(description="Responses in the 5xx range.")
    by_status_class: dict[str, int] = Field(
        default_factory=dict, description="Counts per status class, such as `2xx`."
    )
    slow: int = Field(description="Requests at or above the slow threshold.")
    duration: dict[str, Any] = Field(
        default_factory=dict, description="Count, mean, p50/p95/p99 and maximum, in milliseconds."
    )
    slowest_recent: list[dict[str, Any]] = Field(
        default_factory=list, description="The most recent slow requests, newest first."
    )
    endpoints: dict[str, Any] = Field(
        default_factory=dict, description="Per-route counters, busiest first."
    )


class CacheMetrics(BaseSchema):
    """Cache effectiveness across every namespace."""

    hits: int = Field(description="Reads served from the cache.")
    misses: int = Field(description="Reads that reached the source of truth.")
    lookups: int = Field(description="Reads attempted.")
    hit_rate: float = Field(ge=0, le=1, description="Share of reads that hit.")
    miss_rate: float = Field(ge=0, le=1, description="Share of reads that missed.")
    writes: int = Field(description="Values written into the cache.")
    invalidations: int = Field(description="Entries or scopes invalidated on purpose.")
    errors: int = Field(description="Cache operations that failed and were degraded past.")
    namespaces: dict[str, Any] = Field(
        default_factory=dict, description="The same counters, per namespace."
    )


class MetricsResponse(BaseSchema):
    """Everything this worker has measured since it started."""

    uptime_seconds: float = Field(description="Seconds since the process started.")
    requests: RequestMetrics = Field(description="HTTP traffic and timing.")
    cache: CacheMetrics = Field(description="Cache hit and miss counters.")
    upstreams: dict[str, Any] = Field(
        default_factory=dict,
        description="Call counts and latency per external service: Groq, Tavily, "
        "Nominatim and Overpass.",
    )
    rate_limiting: dict[str, Any] = Field(
        default_factory=dict, description="Requests rejected by the limiter and the guard."
    )
    streaming: dict[str, Any] = Field(
        default_factory=dict, description="Streamed responses, and how many were cancelled."
    )
    background_tasks: dict[str, Any] = Field(
        default_factory=dict, description="Runs, failures and items handled per maintenance job."
    )


class CacheNamespaceReport(BaseSchema):
    """What is currently stored in one cache namespace."""

    entries: int = Field(default=0, description="Keys currently present.")
    ttl_seconds: int | None = Field(default=None, description="Lifetime new entries receive.")
    error: str | None = Field(default=None, description="Why the namespace could not be read.")


class CacheReport(BaseSchema):
    """The state of the cache: what it holds and how well it is working."""

    enabled: bool = Field(description="Whether caching is switched on and reachable.")
    default_ttl_seconds: int = Field(description="Lifetime used where no namespace TTL applies.")
    namespaces: dict[str, CacheNamespaceReport] = Field(
        default_factory=dict, description="Entry counts and lifetimes, per namespace."
    )
    effectiveness: CacheMetrics = Field(description="Hit and miss counters since startup.")
    redis: dict[str, Any] = Field(
        default_factory=dict, description="Redis health, latency and connection-pool usage."
    )
    in_flight_requests: int = Field(
        default=0, description="Pieces of work currently claimed by the de-duplication guard."
    )


class SystemHealthReport(BaseSchema):
    """A deep health report covering dependencies and runtime pressure."""

    status: str = Field(description="Aggregate status: `healthy`, `degraded` or `unhealthy`.")
    version: str = Field(description="Application version.")
    environment: str = Field(description="Deployment environment.")
    uptime_seconds: float = Field(description="Seconds since the process started.")
    components: list[dict[str, Any]] = Field(
        default_factory=list, description="Per-component health, including latency."
    )
    database: dict[str, Any] = Field(
        default_factory=dict, description="Connection-pool usage and latency."
    )
    redis: dict[str, Any] = Field(
        default_factory=dict, description="Connection-pool usage, latency and reconnect count."
    )
    upstreams: dict[str, Any] = Field(
        default_factory=dict, description="Latency and failure counts per external service."
    )
    requests: dict[str, Any] = Field(
        default_factory=dict, description="Throughput, error counts and slow-request totals."
    )
    cache: dict[str, Any] = Field(default_factory=dict, description="Cache hit and miss rates.")
    http: dict[str, Any] = Field(
        default_factory=dict, description="Outbound HTTP pool and timeout policy."
    )


class MaintenanceRequest(BaseSchema):
    """Which housekeeping jobs to run."""

    tasks: list[MaintenanceTask] | None = Field(
        default=None,
        description="Jobs to run. Omit to run all of them.",
        examples=[["expired_cache", "search_history"]],
    )
    wait: bool = Field(
        default=False,
        description=(
            "Run the jobs before answering instead of scheduling them in the "
            "background. Useful from a deployment script that needs the result; "
            "the default returns immediately and lets the jobs run after the "
            "response has been sent."
        ),
    )


class MaintenanceTaskResult(BaseSchema):
    """What one housekeeping job did."""

    task: str = Field(description="Job identifier.")
    removed: int = Field(description="Rows or files deleted.")
    duration_ms: float = Field(description="How long the job took.")
    skipped: str | None = Field(default=None, description="Why the job did not run, if it did not.")
    error: str | None = Field(default=None, description="Error type when the job failed.")


class MaintenanceResponse(BaseSchema):
    """The outcome of a maintenance run, or its acceptance."""

    scheduled: bool = Field(description="Whether the jobs were scheduled rather than awaited.")
    removed: int = Field(default=0, description="Total rows and files deleted.")
    tasks: list[MaintenanceTaskResult] = Field(
        default_factory=list, description="Per-job results, when the run was awaited."
    )
    failed: list[str] = Field(default_factory=list, description="Jobs that failed.")


class CachePurgeRequest(BaseSchema):
    """Which cache entries to drop."""

    namespace: str | None = Field(
        default=None,
        max_length=64,
        description="Namespace to empty. Omit to clear every application namespace.",
        examples=["profile"],
    )


class CachePurgeResult(BaseSchema):
    """How much was dropped from the cache."""

    removed: int = Field(description="Entries deleted.")
    namespace: str = Field(description="What was cleared.")


__all__ = [
    "CacheMetrics",
    "CacheNamespaceReport",
    "CachePurgeRequest",
    "CachePurgeResult",
    "CacheReport",
    "MaintenanceRequest",
    "MaintenanceResponse",
    "MaintenanceTaskResult",
    "MetricsResponse",
    "RequestMetrics",
    "SystemHealthReport",
]
