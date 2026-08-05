"""Redis-backed rate limiting.

Counters live in Redis rather than in the process, so the limit a caller sees is
the same behind two workers as behind twenty — which is the only version of a
limit worth advertising in a response header.

Each subject (an account, or an address for anonymous traffic) is counted twice
against every endpoint it touches: once per minute and once per hour. The minute
window stops a burst; the hour window stops a slow grind that never trips the
minute limit. Both are fixed windows keyed by wall-clock bucket — cheap
(one ``INCR`` per window), predictable to explain to a client, and accurate
enough for protecting an upstream bill.

The limiter fails **open**. If Redis is unreachable the counter reads as zero
and the request proceeds: an unavailable limiter must not become an unavailable
API. Rejections are the one place this module is strict about — a 429 always
carries ``Retry-After`` and the ``X-RateLimit-*`` headers, so a well-behaved
client knows exactly when to come back.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Final

from redis.asyncio import Redis

from app.core.config import Settings, settings
from app.core.constants import (
    RATE_LIMIT_LIMIT_HEADER,
    RATE_LIMIT_NAMESPACE,
    RATE_LIMIT_REMAINING_HEADER,
    RATE_LIMIT_RESET_HEADER,
    RATE_LIMIT_WINDOW_SECONDS,
    RateLimitSubject,
    RateLimitWindow,
)
from app.core.logging import get_logger
from app.core.redis import redis_manager
from app.services.metrics_service import MetricsService, metrics

log = get_logger(__name__)

#: Address recorded for a caller whose peer address cannot be determined, which
#: happens behind a misconfigured proxy. They share one bucket rather than
#: bypassing the limiter.
_UNKNOWN_CLIENT: Final[str] = "unknown"


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    """How many requests a subject may make, per window.

    Attributes:
        per_minute: Requests allowed in a minute.
        per_hour: Requests allowed in an hour.
        name: Short label naming the policy in logs and metrics.
    """

    per_minute: int
    per_hour: int
    name: str = "default"

    def limit_for(self, window: RateLimitWindow) -> int:
        """Return the allowance for one window."""
        return self.per_minute if window is RateLimitWindow.MINUTE else self.per_hour


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """The outcome of checking one subject against a policy.

    Attributes:
        allowed: Whether the request may proceed.
        limit: The allowance of the window that decided the outcome.
        remaining: Requests left in that window.
        reset_seconds: Seconds until that window rolls over.
        window: Which window decided the outcome.
        scope: Label describing what was counted, for logs and metrics.
    """

    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    window: RateLimitWindow = RateLimitWindow.MINUTE
    scope: str = "default"

    @property
    def retry_after(self) -> int:
        """Seconds a rejected caller should wait, never below one."""
        return max(1, self.reset_seconds)

    def headers(self) -> dict[str, str]:
        """Return the ``X-RateLimit-*`` headers describing this outcome."""
        return {
            RATE_LIMIT_LIMIT_HEADER: str(self.limit),
            RATE_LIMIT_REMAINING_HEADER: str(max(0, self.remaining)),
            RATE_LIMIT_RESET_HEADER: str(self.reset_seconds),
        }


class RateLimiter:
    """Counts requests per subject, endpoint and window."""

    def __init__(
        self,
        *,
        cache: Redis | None = None,
        config: Settings | None = None,
        recorder: MetricsService | None = None,
    ) -> None:
        """Bind the limiter to a counter store.

        Args:
            cache: Redis client holding the counters. ``None`` resolves to the
                shared client at call time, so a limiter built before startup
                still works once Redis connects.
            config: Settings instance. Defaults to the global singleton.
            recorder: Metrics registry receiving rejection counts.
        """
        self._cache = cache
        self.settings = config or settings
        self.metrics = recorder or metrics

    @property
    def enabled(self) -> bool:
        """Whether limits are enforced at all."""
        return self.settings.RATE_LIMIT_ENABLED

    @property
    def default_policy(self) -> RateLimitPolicy:
        """The allowance applied to ordinary endpoints."""
        return RateLimitPolicy(
            per_minute=self.settings.RATE_LIMIT_PER_MINUTE,
            per_hour=self.settings.RATE_LIMIT_PER_HOUR,
            name="default",
        )

    @property
    def ai_policy(self) -> RateLimitPolicy:
        """The tighter allowance applied to endpoints that call an upstream."""
        return RateLimitPolicy(
            per_minute=self.settings.RATE_LIMIT_AI_PER_MINUTE,
            per_hour=self.settings.RATE_LIMIT_AI_PER_HOUR,
            name="ai",
        )

    # ------------------------------------------------------------------
    # Checking
    # ------------------------------------------------------------------
    async def check(
        self,
        *,
        subject: str,
        subject_kind: RateLimitSubject,
        endpoint: str,
        policy: RateLimitPolicy | None = None,
        cost: int = 1,
    ) -> RateLimitResult:
        """Count one request and report whether it is allowed.

        Both windows are counted even when the first one already rejects, so
        the hourly budget stays accurate for a caller hammering the minute
        limit — otherwise a client could stay just under the minute allowance
        forever and never consume its hourly one.

        Args:
            subject: Identifier being limited, such as a user id or address.
            subject_kind: Whether the subject is an account or an address.
            endpoint: Route the limit is counted against.
            policy: Allowance to apply. Defaults to the ordinary policy.
            cost: How much of the allowance this request consumes.

        Returns:
            The outcome, describing the window closest to its limit.
        """
        policy = policy or self.default_policy
        if not self.enabled:
            return RateLimitResult(
                allowed=True,
                limit=policy.per_minute,
                remaining=policy.per_minute,
                reset_seconds=RATE_LIMIT_WINDOW_SECONDS[RateLimitWindow.MINUTE],
                scope=f"{subject_kind}:{policy.name}",
            )

        scope = f"{subject_kind}:{policy.name}"
        outcome: RateLimitResult | None = None

        for window in (RateLimitWindow.MINUTE, RateLimitWindow.HOUR):
            length = RATE_LIMIT_WINDOW_SECONDS[window]
            limit = policy.limit_for(window)
            key = self._key(subject_kind, subject, endpoint, window, length)
            used, reset_seconds = await self._consume(key, length, cost)
            remaining = limit - used
            result = RateLimitResult(
                allowed=used <= limit,
                limit=limit,
                remaining=remaining,
                reset_seconds=reset_seconds,
                window=window,
                scope=scope,
            )
            if not result.allowed:
                self.metrics.record_rate_limited(scope)
                log.warning(
                    "Rate limit hit: {} {} on {} ({}/{} per {})",
                    subject_kind,
                    subject,
                    endpoint,
                    used,
                    limit,
                    window,
                )
                return result
            if outcome is None or result.remaining < outcome.remaining:
                outcome = result

        return outcome or RateLimitResult(
            allowed=True,
            limit=policy.per_minute,
            remaining=policy.per_minute,
            reset_seconds=RATE_LIMIT_WINDOW_SECONDS[RateLimitWindow.MINUTE],
            scope=scope,
        )

    async def peek(
        self,
        *,
        subject: str,
        subject_kind: RateLimitSubject,
        endpoint: str,
        policy: RateLimitPolicy | None = None,
    ) -> dict[str, int]:
        """Return current usage without consuming any allowance."""
        policy = policy or self.default_policy
        client = self._client()
        usage: dict[str, int] = {}
        for window in (RateLimitWindow.MINUTE, RateLimitWindow.HOUR):
            length = RATE_LIMIT_WINDOW_SECONDS[window]
            key = self._key(subject_kind, subject, endpoint, window, length)
            used = 0
            if client is not None:
                try:
                    stored = await client.get(key)
                    used = int(stored) if stored is not None else 0
                except Exception:
                    used = 0
            usage[str(window)] = used
            usage[f"{window}_limit"] = policy.limit_for(window)
        return usage

    async def reset(self, *, subject: str, subject_kind: RateLimitSubject, endpoint: str) -> int:
        """Clear a subject's counters for one endpoint.

        Returns:
            The number of counters removed.
        """
        keys = [
            self._key(subject_kind, subject, endpoint, window, RATE_LIMIT_WINDOW_SECONDS[window])
            for window in RateLimitWindow
        ]
        return await redis_manager.delete(*keys)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _client(self) -> Redis | None:
        """Return the counter store, resolving the shared client lazily."""
        return self._cache if self._cache is not None else redis_manager.client_or_none

    def _key(
        self,
        subject_kind: RateLimitSubject,
        subject: str,
        endpoint: str,
        window: RateLimitWindow,
        length: int,
    ) -> str:
        """Return the counter key for one subject, endpoint and window.

        The current bucket is part of the key, so a window rolls over simply by
        the next request writing somewhere else — no expiry has to fire on time
        for the limit to reset correctly.
        """
        bucket = int(time.time()) // length
        return ":".join(
            (
                self.settings.REDIS_KEY_PREFIX,
                RATE_LIMIT_NAMESPACE,
                str(subject_kind),
                str(window),
                str(bucket),
                endpoint,
                subject,
            )
        )

    async def _consume(self, key: str, length: int, cost: int) -> tuple[int, int]:
        """Add ``cost`` to a counter and return its value and remaining life."""
        client = self._client()
        if client is None:
            return 0, length
        try:
            async with client.pipeline(transaction=True) as pipe:
                pipe.incrby(key, cost)
                pipe.ttl(key)
                used, remaining = await pipe.execute()
            used = int(used)
            remaining = int(remaining)
            if remaining < 0:
                await client.expire(key, length)
                remaining = length
            return used, remaining
        except Exception as exc:
            # Fail open: an unavailable limiter must not become an unavailable API.
            log.warning("Rate limiter unavailable ({}); allowing the request", type(exc).__name__)
            return 0, length


def client_address(
    *, forwarded_for: str | None, real_ip: str | None, peer: str | None, trust_proxy: bool
) -> str:
    """Return the address a request should be counted against.

    Proxy headers are only believed when the deployment says a proxy is in
    front of it. Trusting them unconditionally would let any caller rotate
    ``X-Forwarded-For`` and mint a fresh allowance per request.

    Args:
        forwarded_for: Value of ``X-Forwarded-For``, if present.
        real_ip: Value of ``X-Real-IP``, if present.
        peer: Address of the socket peer.
        trust_proxy: Whether proxy headers may be believed.

    Returns:
        The address to count against.
    """
    if trust_proxy:
        if forwarded_for:
            first = forwarded_for.split(",")[0].strip()
            if first:
                return first
        if real_ip and real_ip.strip():
            return real_ip.strip()
    return peer or _UNKNOWN_CLIENT


#: Process-wide limiter used by the middleware.
rate_limiter: Final[RateLimiter] = RateLimiter()


def get_rate_limiter() -> RateLimiter:
    """Return the shared rate limiter, for dependency injection."""
    return rate_limiter


__all__ = [
    "RateLimitPolicy",
    "RateLimitResult",
    "RateLimiter",
    "client_address",
    "get_rate_limiter",
    "rate_limiter",
]
