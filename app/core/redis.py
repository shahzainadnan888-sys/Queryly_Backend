"""Redis connection manager: pooling, retries, reconnection and health.

One pool serves the whole process. Everything above this module — caching,
rate limiting, token revocation, single-flight locks — borrows a connection
from it rather than opening its own, so the number of sockets a deployment
holds against Redis is a configured number and not a function of how many
features happen to be enabled.

Two properties matter more than speed here:

* **A blip must not become an outage.** The client retries connection errors
  and timeouts with exponential backoff, and a failed health check triggers a
  rebuild of the pool rather than leaving a dead client in place.
* **A Redis outage must not become an API outage.** Nothing in this module
  raises on the read path; callers that cannot reach the cache fall back to
  the source of truth. Only an uninitialised client is an error, because that
  is a programming mistake rather than an operational one.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any, Final, Self

from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.config import Settings, settings
from app.core.exceptions import CacheError
from app.core.logging import get_logger
from app.utils.serialization import dumps, try_loads

log = get_logger(__name__)

#: Errors worth retrying: the command never reached the server, or the answer
#: never came back. Both are safe to repeat for the idempotent commands this
#: application issues.
_RETRYABLE_ERRORS: Final[tuple[type[Exception], ...]] = (
    RedisConnectionError,
    RedisTimeoutError,
)

#: Backoff bounds for the built-in retry, in seconds.
_BACKOFF_BASE: Final[float] = 0.05
_BACKOFF_CAP: Final[float] = 1.0
_RETRY_ATTEMPTS: Final[int] = 3

#: How often the client checks an idle pooled connection is still alive.
_HEALTH_CHECK_INTERVAL_SECONDS: Final[int] = 30

#: Keys deleted per round when clearing a prefix, so a large namespace is
#: removed without one enormous command.
_DELETE_BATCH: Final[int] = 256

#: Minimum gap between two rebuilds, so a hard outage cannot turn every failed
#: health check into a fresh pool.
_RECONNECT_COOLDOWN_SECONDS: Final[float] = 5.0


class RedisManager:
    """Owns the singleton Redis client and its connection pool."""

    _instance: Self | None = None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        """Return the process-wide manager instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config: Settings | None = None) -> None:
        """Initialise the manager without opening any connection."""
        if getattr(self, "_initialised", False):
            return
        self._settings: Settings = config or settings
        self._pool: ConnectionPool | None = None
        self._client: Redis | None = None
        self._lock = asyncio.Lock()
        self._last_reconnect: float = 0.0
        self._reconnects: int = 0
        self._initialised = True

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def client(self) -> Redis:
        """Return the active Redis client.

        Raises:
            CacheError: If the client has not been initialised yet.
        """
        if self._client is None:
            raise CacheError("Redis client is not initialised.")
        return self._client

    @property
    def is_connected(self) -> bool:
        """Whether the Redis client has been created."""
        return self._client is not None

    @property
    def client_or_none(self) -> Redis | None:
        """Return the client, or ``None`` when Redis was never initialised.

        Callers that degrade gracefully use this instead of :attr:`client`, so
        an unconfigured cache is a missing feature rather than an exception.
        """
        return self._client

    @property
    def reconnect_count(self) -> int:
        """How many times the pool has been rebuilt since startup."""
        return self._reconnects

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def connect(self) -> None:
        """Create the connection pool and client. Idempotent."""
        async with self._lock:
            if self._client is not None:
                log.debug("Redis client already initialised; skipping")
                return
            self._open()

    def _open(self) -> None:
        """Build the pool and client. Callers hold the lock."""
        retry = Retry(ExponentialBackoff(cap=_BACKOFF_CAP, base=_BACKOFF_BASE), _RETRY_ATTEMPTS)
        self._pool = ConnectionPool.from_url(
            self._settings.redis_connection_url,
            max_connections=self._settings.REDIS_MAX_CONNECTIONS,
            socket_timeout=self._settings.REDIS_SOCKET_TIMEOUT,
            socket_connect_timeout=self._settings.REDIS_SOCKET_CONNECT_TIMEOUT,
            socket_keepalive=True,
            health_check_interval=_HEALTH_CHECK_INTERVAL_SECONDS,
            decode_responses=True,
            retry=retry,
            retry_on_error=list(_RETRYABLE_ERRORS),
        )
        self._client = Redis(connection_pool=self._pool)
        log.info(
            "Redis client created (host={}, max_connections={})",
            self._settings.redis_host,
            self._settings.REDIS_MAX_CONNECTIONS,
        )

    async def disconnect(self) -> None:
        """Close the client and release every pooled connection."""
        async with self._lock:
            await self._close()
        log.info("Redis client closed")

    async def _close(self) -> None:
        """Tear down the client and pool. Callers hold the lock."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except (RedisError, OSError) as exc:  # a closing socket may already be gone
                log.debug("Redis client close raised {}", type(exc).__name__)
            self._client = None
        if self._pool is not None:
            try:
                await self._pool.aclose()
            except (RedisError, OSError) as exc:
                log.debug("Redis pool close raised {}", type(exc).__name__)
            self._pool = None

    async def reconnect(self) -> bool:
        """Rebuild the pool after a failure.

        Rebuilding is rate limited: while Redis is genuinely down every request
        would otherwise try to build a pool, turning one outage into a second
        one inside this process.

        Returns:
            Whether the rebuilt client answers a ``PING``.
        """
        async with self._lock:
            now = time.monotonic()
            if now - self._last_reconnect < _RECONNECT_COOLDOWN_SECONDS:
                log.debug("Skipping Redis reconnect; another one just happened")
                return False
            self._last_reconnect = now
            self._reconnects += 1
            log.warning("Rebuilding the Redis connection pool (attempt {})", self._reconnects)
            await self._close()
            self._open()

        healthy = await self.ping()
        log.info("Redis reconnect {}", "succeeded" if healthy else "did not restore the connection")
        return healthy

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def ping(self) -> bool:
        """Return ``True`` when the Redis server answers a ``PING``."""
        client = self._client
        if client is None:
            return False
        try:
            return bool(await client.ping())
        except (RedisError, OSError) as exc:
            log.warning("Redis ping failed: {}", type(exc).__name__)
            return False

    async def health(self, *, reconnect_on_failure: bool = True) -> dict[str, Any]:
        """Return a health report for the Redis component.

        Args:
            reconnect_on_failure: Whether a failed ping should rebuild the pool
                before the report is returned. Probes want this; a metrics
                snapshot being rendered a hundred times a minute does not.

        Returns:
            The report, including latency and pool utilisation.
        """
        started = time.perf_counter()
        healthy = await self.ping()
        if not healthy and reconnect_on_failure and self._client is not None:
            healthy = await self.reconnect()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)

        report: dict[str, Any] = {
            "healthy": healthy,
            "latency_ms": latency_ms,
            "host": self._settings.redis_host,
            "reconnects": self._reconnects,
        }
        report |= self.pool_stats()
        if healthy:
            report |= await self._server_info()
        return report

    def pool_stats(self) -> dict[str, Any]:
        """Return how much of the connection pool is currently in use.

        A pool that is permanently saturated is the first thing to look at when
        Redis latency climbs, so the numbers are reported next to the latency.
        """
        pool = self._pool
        if pool is None:
            return {"pool": {"configured": self._settings.REDIS_MAX_CONNECTIONS}}
        in_use = len(getattr(pool, "_in_use_connections", ()) or ())
        available = len(getattr(pool, "_available_connections", ()) or ())
        return {
            "pool": {
                "configured": self._settings.REDIS_MAX_CONNECTIONS,
                "in_use": in_use,
                "available": available,
                "created": in_use + available,
            }
        }

    async def _server_info(self) -> dict[str, Any]:
        """Return a small, non-sensitive subset of ``INFO`` fields."""
        client = self._client
        if client is None:
            return {}
        try:
            info = await client.info("server")
        except (RedisError, OSError) as exc:  # Upstash restricts some commands
            log.debug("Redis INFO unavailable: {}", type(exc).__name__)
            return {}
        return {"version": info.get("redis_version")} if isinstance(info, dict) else {}

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------
    def namespaced(self, *parts: Any) -> str:
        """Return a key prefixed with the configured application namespace.

        Args:
            *parts: Key segments joined with ``:``.

        Returns:
            The fully namespaced Redis key.
        """
        segments = (str(part).strip(":") for part in parts if part is not None and part != "")
        return ":".join((self._settings.REDIS_KEY_PREFIX, *(s for s in segments if s)))

    def pattern(self, *parts: Any) -> str:
        """Return a namespaced ``SCAN`` pattern matching a subtree of keys."""
        return f"{self.namespaced(*parts)}:*"

    # ------------------------------------------------------------------
    # Value helpers
    #
    # Thin, fail-open wrappers used by the caching and rate-limiting layers.
    # They never raise on a Redis failure: the caller's fallback is always
    # better than a 500.
    # ------------------------------------------------------------------
    async def get_json(self, key: str) -> Any | None:
        """Return a decoded JSON value, or ``None`` when absent or unreadable."""
        client = self._client
        if client is None:
            return None
        try:
            raw = await client.get(key)
        except (RedisError, OSError) as exc:
            log.warning("Redis GET failed for {}: {}", key, type(exc).__name__)
            return None
        return try_loads(raw)

    async def set_json(self, key: str, value: Any, *, ttl_seconds: int | None = None) -> bool:
        """Store a value as JSON under ``key``.

        Args:
            key: Fully namespaced key.
            value: Any value the serializer understands.
            ttl_seconds: Lifetime in seconds. ``None`` uses the configured
                default; a key without any expiry is never written, because an
                unbounded cache eventually becomes an outage.

        Returns:
            Whether the value was stored.
        """
        client = self._client
        if client is None:
            return False
        try:
            payload = dumps(value)
        except TypeError as exc:
            log.warning("Refusing to cache an unserialisable value at {}: {}", key, exc)
            return False
        try:
            await client.set(
                key, payload, ex=ttl_seconds or self._settings.CACHE_DEFAULT_TTL_SECONDS
            )
        except (RedisError, OSError) as exc:
            log.warning("Redis SET failed for {}: {}", key, type(exc).__name__)
            return False
        return True

    async def delete(self, *keys: str) -> int:
        """Delete keys, returning how many were removed."""
        client = self._client
        if client is None or not keys:
            return 0
        try:
            return int(await client.delete(*keys))
        except (RedisError, OSError) as exc:
            log.warning("Redis DEL failed: {}", type(exc).__name__)
            return 0

    async def delete_pattern(self, pattern: str) -> int:
        """Delete every key matching a ``SCAN`` pattern.

        Scanning is deliberate: ``KEYS`` blocks the server, and the patterns
        used here cover maintenance and operator-triggered purges rather than
        the request path.

        Args:
            pattern: A glob such as ``queryly:cache:profile:*``.

        Returns:
            The number of keys removed.
        """
        client = self._client
        if client is None:
            return 0
        removed = 0
        batch: list[str] = []
        try:
            async for key in client.scan_iter(match=pattern, count=_DELETE_BATCH):
                batch.append(key)
                if len(batch) >= _DELETE_BATCH:
                    removed += await self.delete(*batch)
                    batch.clear()
            if batch:
                removed += await self.delete(*batch)
        except (RedisError, OSError) as exc:
            log.warning("Redis SCAN failed for {}: {}", pattern, type(exc).__name__)
        return removed

    async def ttl(self, key: str) -> int | None:
        """Return the seconds left on a key.

        Returns:
            The remaining lifetime, ``None`` when the key is gone, and ``-1``
            when it exists without an expiry.
        """
        client = self._client
        if client is None:
            return None
        try:
            remaining = int(await client.ttl(key))
        except (RedisError, OSError):
            return None
        if remaining == -2:
            return None
        return remaining

    async def expire(self, key: str, ttl_seconds: int) -> bool:
        """Set or refresh the lifetime of an existing key."""
        client = self._client
        if client is None:
            return False
        try:
            return bool(await client.expire(key, ttl_seconds))
        except (RedisError, OSError):
            return False

    async def increment(self, key: str, *, ttl_seconds: int) -> tuple[int, int]:
        """Increment a counter, giving it a lifetime on first use.

        Both commands travel in one pipeline, so a counter can never be created
        without an expiry — the failure mode that turns a rate limiter into a
        permanent ban.

        Args:
            key: Fully namespaced counter key.
            ttl_seconds: Lifetime applied when the counter is created.

        Returns:
            The counter value and the seconds left on it. ``(0, ttl)`` is
            returned when Redis is unreachable, which reads as "no usage
            recorded" and therefore never blocks a caller.
        """
        client = self._client
        if client is None:
            return 0, ttl_seconds
        try:
            async with client.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.ttl(key)
                count, remaining = await pipe.execute()
            count = int(count)
            remaining = int(remaining)
            if remaining < 0:
                await client.expire(key, ttl_seconds)
                remaining = ttl_seconds
            return count, remaining
        except (RedisError, OSError) as exc:
            log.warning("Redis INCR failed for {}: {}", key, type(exc).__name__)
            return 0, ttl_seconds

    async def acquire_flag(
        self,
        key: str,
        *,
        ttl_seconds: int,
        token: str = "1",  # noqa: S107 - an ownership marker, not a credential
    ) -> bool:
        """Set a key only if it is absent, returning whether this caller won.

        A Redis outage returns ``True``: locks are an optimisation, and losing
        them must not stop work from happening.
        """
        client = self._client
        if client is None:
            return True
        try:
            return bool(await client.set(key, token, ex=ttl_seconds, nx=True))
        except (RedisError, OSError) as exc:
            log.warning("Redis SET NX failed for {}: {}", key, type(exc).__name__)
            return True

    async def release_flag(self, key: str) -> None:
        """Delete a flag set by :meth:`acquire_flag`."""
        await self.delete(key)


#: Process-wide Redis manager.
redis_manager: Final[RedisManager] = RedisManager()


async def get_redis() -> AsyncIterator[Redis]:
    """FastAPI dependency yielding the shared Redis client.

    Yields:
        The pooled :class:`redis.asyncio.Redis` client.
    """
    yield redis_manager.client


async def init_redis() -> None:
    """Initialise the Redis client during application startup."""
    await redis_manager.connect()


async def close_redis() -> None:
    """Close the Redis client during application shutdown."""
    await redis_manager.disconnect()


async def check_redis_health() -> dict[str, Any]:
    """Return the Redis health report."""
    return await redis_manager.health()


__all__ = [
    "RedisManager",
    "check_redis_health",
    "close_redis",
    "get_redis",
    "init_redis",
    "redis_manager",
]
