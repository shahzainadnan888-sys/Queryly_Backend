"""In-process runtime metrics.

What the platform needs to answer at 3 a.m. is narrow: how much traffic is
arriving, how slow it is, what share of it the cache absorbed, and which
upstream is dragging. That fits in a few counters and histograms held in
memory, which is what this module keeps.

Deliberately *not* a time series. Nothing here is persisted and nothing is
aggregated across processes: the numbers describe one worker since it started,
which is exactly what a scrape from Prometheus or a load balancer's health page
consumes. Keeping it in memory means recording a measurement costs a dictionary
update, so the hot path can afford to record everything.

Recording is lock-free by design. A single event loop mutates these structures,
and every update is a whole statement — an increment or an append — so no
partially-updated snapshot can be observed.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Final, Self

from app.core.constants import (
    LATENCY_BUCKETS_MS,
    METRICS_MAX_TRACKED_ENDPOINTS,
    SLOW_REQUEST_SAMPLE_SIZE,
    UpstreamName,
)
from app.core.logging import get_logger

log = get_logger(__name__)

#: Rounding applied to reported millisecond figures.
_PRECISION: Final[int] = 2


def _percentile_from_buckets(buckets: dict[float, int], total: int, quantile: float) -> float:
    """Return an upper bound for a quantile, read off cumulative buckets.

    Bucketed percentiles are approximate by construction — the answer is the
    upper edge of the bucket the quantile falls into — which is the right
    trade: an exact p95 would mean keeping every sample.

    Args:
        buckets: Bucket upper bound mapped to its count.
        total: Number of samples recorded.
        quantile: Quantile between 0 and 1.

    Returns:
        The bucket bound at or above the quantile, or ``0.0`` without samples.
    """
    if total <= 0:
        return 0.0
    target = quantile * total
    seen = 0
    for bound in sorted(buckets):
        seen += buckets[bound]
        if seen >= target:
            return bound
    return float("inf")


@dataclass(slots=True)
class Histogram:
    """Counts, totals and buckets for a stream of durations."""

    count: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0
    buckets: dict[float, int] = field(default_factory=lambda: dict.fromkeys(LATENCY_BUCKETS_MS, 0))
    overflow: int = 0

    def record(self, duration_ms: float) -> None:
        """Add one measurement."""
        self.count += 1
        self.total_ms += duration_ms
        self.max_ms = max(self.max_ms, duration_ms)
        for bound in LATENCY_BUCKETS_MS:
            if duration_ms <= bound:
                self.buckets[bound] += 1
                return
        self.overflow += 1

    @property
    def average_ms(self) -> float:
        """Mean duration, or ``0.0`` when nothing has been recorded."""
        return round(self.total_ms / self.count, _PRECISION) if self.count else 0.0

    def quantile_ms(self, quantile: float) -> float:
        """Return the bucketed upper bound for a quantile."""
        if self.overflow and quantile * self.count > self.count - self.overflow:
            return round(self.max_ms, _PRECISION)
        value = _percentile_from_buckets(self.buckets, self.count, quantile)
        return round(self.max_ms, _PRECISION) if value == float("inf") else round(value, _PRECISION)

    def snapshot(self) -> dict[str, Any]:
        """Return the histogram as plain data."""
        return {
            "count": self.count,
            "average_ms": self.average_ms,
            "p50_ms": self.quantile_ms(0.50),
            "p95_ms": self.quantile_ms(0.95),
            "p99_ms": self.quantile_ms(0.99),
            "max_ms": round(self.max_ms, _PRECISION),
        }


@dataclass(slots=True)
class EndpointStats:
    """Traffic and timing for one route."""

    requests: int = 0
    errors: int = 0
    slow: int = 0
    durations: Histogram = field(default_factory=Histogram)

    def snapshot(self) -> dict[str, Any]:
        """Return the route's counters as plain data."""
        return {
            "requests": self.requests,
            "errors": self.errors,
            "slow": self.slow,
            **self.durations.snapshot(),
        }


@dataclass(slots=True)
class CacheStats:
    """Hits, misses, writes and failures for one cache namespace."""

    hits: int = 0
    misses: int = 0
    writes: int = 0
    invalidations: int = 0
    errors: int = 0

    @property
    def lookups(self) -> int:
        """Reads served, whether they hit or missed."""
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        """Share of reads answered from the cache, between 0 and 1."""
        return round(self.hits / self.lookups, 4) if self.lookups else 0.0

    @property
    def miss_rate(self) -> float:
        """Share of reads that had to reach the source of truth."""
        return round(1.0 - self.hit_rate, 4) if self.lookups else 0.0

    def snapshot(self) -> dict[str, Any]:
        """Return the namespace's counters as plain data."""
        return {
            "hits": self.hits,
            "misses": self.misses,
            "writes": self.writes,
            "invalidations": self.invalidations,
            "errors": self.errors,
            "hit_rate": self.hit_rate,
            "miss_rate": self.miss_rate,
        }


@dataclass(slots=True)
class UpstreamStats:
    """Call counts and latency for one external service."""

    calls: int = 0
    failures: int = 0
    timeouts: int = 0
    durations: Histogram = field(default_factory=Histogram)

    def snapshot(self) -> dict[str, Any]:
        """Return the upstream's counters as plain data."""
        return {
            "calls": self.calls,
            "failures": self.failures,
            "timeouts": self.timeouts,
            **self.durations.snapshot(),
        }


@dataclass(slots=True)
class TaskStats:
    """Runs, failures and duration for one background task."""

    runs: int = 0
    failures: int = 0
    items: int = 0
    last_duration_ms: float = 0.0

    def snapshot(self) -> dict[str, Any]:
        """Return the task's counters as plain data."""
        return {
            "runs": self.runs,
            "failures": self.failures,
            "items": self.items,
            "last_duration_ms": round(self.last_duration_ms, _PRECISION),
        }


@dataclass(slots=True)
class SlowRequest:
    """One request kept for inspection because it crossed the slow threshold."""

    method: str
    path: str
    status_code: int
    duration_ms: float
    request_id: str | None = None

    def snapshot(self) -> dict[str, Any]:
        """Return the sample as plain data."""
        return {
            "method": self.method,
            "path": self.path,
            "status_code": self.status_code,
            "duration_ms": round(self.duration_ms, _PRECISION),
            "request_id": self.request_id,
        }


class MetricsService:
    """Collects and reports the runtime counters for one worker process."""

    _instance: Self | None = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        """Return the process-wide metrics registry."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        """Create empty counters. Idempotent for the singleton."""
        if getattr(self, "_initialised", False):
            return
        self._started_at = time.time()
        self._started_monotonic = time.monotonic()
        self.reset()
        self._initialised = True

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def record_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_ms: float,
        slow_threshold_ms: float,
        request_id: str | None = None,
    ) -> bool:
        """Record one finished HTTP request.

        Args:
            method: HTTP method.
            path: Route template when known, else the raw path.
            status_code: Status the client received.
            duration_ms: Wall-clock handling time.
            slow_threshold_ms: Duration at or above which the request counts as
                slow.
            request_id: Correlation id, kept with slow samples so a slow request
                can be traced back to its log lines.

        Returns:
            Whether the request was counted as slow.
        """
        self._requests += 1
        self._status_classes[f"{status_code // 100}xx"] = (
            self._status_classes.get(f"{status_code // 100}xx", 0) + 1
        )
        self._durations.record(duration_ms)
        if status_code >= 500:
            self._server_errors += 1
        elif status_code >= 400:
            self._client_errors += 1

        stats = self._endpoint(method, path)
        stats.requests += 1
        stats.durations.record(duration_ms)
        if status_code >= 400:
            stats.errors += 1

        is_slow = duration_ms >= slow_threshold_ms
        if is_slow:
            self._slow_requests += 1
            stats.slow += 1
            self._slow_samples.append(
                SlowRequest(
                    method=method,
                    path=path,
                    status_code=status_code,
                    duration_ms=duration_ms,
                    request_id=request_id,
                )
            )
        return is_slow

    def record_cache_hit(self, namespace: str) -> None:
        """Count a read served from the cache."""
        self._cache_namespace(namespace).hits += 1

    def record_cache_miss(self, namespace: str) -> None:
        """Count a read that had to reach the source of truth."""
        self._cache_namespace(namespace).misses += 1

    def record_cache_write(self, namespace: str) -> None:
        """Count a value written into the cache."""
        self._cache_namespace(namespace).writes += 1

    def record_cache_invalidation(self, namespace: str, count: int = 1) -> None:
        """Count cache entries removed on purpose."""
        self._cache_namespace(namespace).invalidations += count

    def record_cache_error(self, namespace: str) -> None:
        """Count a cache operation that failed and was degraded past."""
        self._cache_namespace(namespace).errors += 1

    def record_upstream(
        self,
        upstream: UpstreamName | str,
        duration_ms: float,
        *,
        failed: bool = False,
        timed_out: bool = False,
    ) -> None:
        """Record one call to an external service.

        Args:
            upstream: Which service was called.
            duration_ms: Wall-clock duration of the call.
            failed: Whether the call ended in an error.
            timed_out: Whether the error was a timeout.
        """
        stats = self._upstream(str(upstream))
        stats.calls += 1
        stats.durations.record(duration_ms)
        if failed:
            stats.failures += 1
        if timed_out:
            stats.timeouts += 1

    def record_rate_limited(self, scope: str) -> None:
        """Count a request rejected by the rate limiter."""
        self._rate_limited[scope] = self._rate_limited.get(scope, 0) + 1

    def record_duplicate_request(self, scope: str) -> None:
        """Count a request rejected as an in-flight duplicate."""
        self._duplicates[scope] = self._duplicates.get(scope, 0) + 1

    def record_task(
        self, name: str, *, duration_ms: float, items: int = 0, failed: bool = False
    ) -> None:
        """Record one background task run.

        Args:
            name: Task identifier.
            duration_ms: How long the run took.
            items: Rows or files the run acted on.
            failed: Whether the run raised.
        """
        stats = self._tasks.setdefault(name, TaskStats())
        stats.runs += 1
        stats.items += items
        stats.last_duration_ms = duration_ms
        if failed:
            stats.failures += 1

    def record_stream(self, *, cancelled: bool = False) -> None:
        """Record a streamed response, and whether the client walked away."""
        self._streams += 1
        if cancelled:
            self._streams_cancelled += 1

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Return every counter as plain data."""
        uptime = round(time.monotonic() - self._started_monotonic, 3)
        return {
            "uptime_seconds": uptime,
            "requests": self.request_snapshot(uptime),
            "cache": self.cache_snapshot(),
            "upstreams": {
                name: stats.snapshot() for name, stats in sorted(self._upstreams.items())
            },
            "rate_limiting": {
                "rejected": sum(self._rate_limited.values()),
                "by_scope": dict(sorted(self._rate_limited.items())),
                "duplicates_rejected": sum(self._duplicates.values()),
            },
            "streaming": {
                "responses": self._streams,
                "cancelled": self._streams_cancelled,
            },
            "background_tasks": {
                name: stats.snapshot() for name, stats in sorted(self._tasks.items())
            },
        }

    def request_snapshot(self, uptime_seconds: float | None = None) -> dict[str, Any]:
        """Return the HTTP counters, including the slow-request samples."""
        uptime = (
            uptime_seconds
            if uptime_seconds is not None
            else round(time.monotonic() - self._started_monotonic, 3)
        )
        return {
            "total": self._requests,
            "per_second": round(self._requests / uptime, 4) if uptime > 0 else 0.0,
            "client_errors": self._client_errors,
            "server_errors": self._server_errors,
            "by_status_class": dict(sorted(self._status_classes.items())),
            "slow": self._slow_requests,
            "duration": self._durations.snapshot(),
            "slowest_recent": [sample.snapshot() for sample in reversed(self._slow_samples)],
            "endpoints": {
                route: stats.snapshot()
                for route, stats in sorted(
                    self._endpoints.items(), key=lambda item: item[1].requests, reverse=True
                )
            },
        }

    def cache_snapshot(self) -> dict[str, Any]:
        """Return per-namespace cache counters plus the overall hit rate."""
        hits = sum(stats.hits for stats in self._caches.values())
        misses = sum(stats.misses for stats in self._caches.values())
        lookups = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "lookups": lookups,
            "hit_rate": round(hits / lookups, 4) if lookups else 0.0,
            "miss_rate": round(misses / lookups, 4) if lookups else 0.0,
            "writes": sum(stats.writes for stats in self._caches.values()),
            "invalidations": sum(stats.invalidations for stats in self._caches.values()),
            "errors": sum(stats.errors for stats in self._caches.values()),
            "namespaces": {name: stats.snapshot() for name, stats in sorted(self._caches.items())},
        }

    def upstream_snapshot(self) -> dict[str, Any]:
        """Return latency and failure counts per external service."""
        return {name: stats.snapshot() for name, stats in sorted(self._upstreams.items())}

    @property
    def started_at(self) -> float:
        """Unix timestamp of when collection started."""
        return self._started_at

    def reset(self) -> None:
        """Clear every counter.

        Used by the tests, and by an operator who wants a clean window after a
        deployment rather than numbers averaged over the incident before it.
        """
        self._requests = 0
        self._client_errors = 0
        self._server_errors = 0
        self._slow_requests = 0
        self._streams = 0
        self._streams_cancelled = 0
        self._status_classes: dict[str, int] = {}
        self._durations = Histogram()
        self._endpoints: dict[str, EndpointStats] = {}
        self._caches: dict[str, CacheStats] = {}
        self._upstreams: dict[str, UpstreamStats] = {}
        self._rate_limited: dict[str, int] = {}
        self._duplicates: dict[str, int] = {}
        self._tasks: dict[str, TaskStats] = {}
        self._slow_samples: deque[SlowRequest] = deque(maxlen=SLOW_REQUEST_SAMPLE_SIZE)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _endpoint(self, method: str, path: str) -> EndpointStats:
        """Return the counters for a route, folding the long tail together.

        A route template is bounded, but a 404-scanner is not: without a cap,
        one crawler would grow this dictionary without limit.
        """
        key = f"{method} {path}"
        if key not in self._endpoints and len(self._endpoints) >= METRICS_MAX_TRACKED_ENDPOINTS:
            key = "other"
        return self._endpoints.setdefault(key, EndpointStats())

    def _cache_namespace(self, namespace: str) -> CacheStats:
        """Return the counters for a cache namespace."""
        return self._caches.setdefault(namespace, CacheStats())

    def _upstream(self, name: str) -> UpstreamStats:
        """Return the counters for an external service."""
        return self._upstreams.setdefault(name, UpstreamStats())


#: Process-wide metrics registry. Imported directly by the middleware and the
#: provider clients, which have no dependency-injection scope to draw from.
metrics: Final[MetricsService] = MetricsService()


@asynccontextmanager
async def track_upstream(
    upstream: UpstreamName | str, *, recorder: MetricsService | None = None
) -> AsyncIterator[None]:
    """Time a call to an external service and record how it ended.

    Wraps the call itself rather than the error translation around it, so the
    recorded duration is the time the upstream actually took and a failure is
    counted even though the caller converts it into a domain error afterwards.

    Args:
        upstream: Which service is being called.
        recorder: Metrics registry. Defaults to the shared one.

    Yields:
        Control to the caller performing the request.
    """
    registry = recorder or metrics
    started = time.perf_counter()
    failed = False
    timed_out = False
    try:
        yield
    except Exception as exc:
        failed = True
        timed_out = isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()
        raise
    finally:
        registry.record_upstream(
            upstream,
            (time.perf_counter() - started) * 1000,
            failed=failed,
            timed_out=timed_out,
        )


def get_metrics_service() -> MetricsService:
    """Return the shared metrics registry, for dependency injection."""
    return metrics


__all__ = [
    "CacheStats",
    "EndpointStats",
    "Histogram",
    "MetricsService",
    "SlowRequest",
    "TaskStats",
    "UpstreamStats",
    "get_metrics_service",
    "metrics",
    "track_upstream",
]
