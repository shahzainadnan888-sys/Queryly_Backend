"""The reusable application cache.

One object every service can hold, with three things worth knowing about it.

**Keys carry a version.** A cached key embeds a counter held under the scope it
belongs to — a user, a conversation, the whole deployment. Invalidating a scope
increments that counter, and every key built from it becomes unreachable at
once. That turns "forget everything cached about this user" into a single
``INCR`` instead of a ``SCAN`` across the keyspace, and it means a new cache
namespace added later is invalidated correctly without anyone remembering to
extend a delete list.

**Every operation fails open.** A cache read that cannot reach Redis is a miss,
a write that fails is dropped, and an invalidation that fails is logged. The
source of truth is always the database; the cache only decides how often it is
asked.

**Absence is cacheable.** A miss that costs a database round trip is worth
remembering, so :meth:`get_or_set` stores a sentinel for a factory that legitimately
returned nothing, and reads it back as ``None`` without a second query.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, settings
from app.core.constants import (
    CACHE_MAX_VALUE_BYTES,
    CACHE_NAMESPACE,
    CACHE_NULL_SENTINEL,
    CACHE_VERSION_NAMESPACE,
    CACHE_VERSION_TTL_SECONDS,
    CacheNamespace,
    CacheScope,
)
from app.core.logging import get_logger
from app.core.security import hash_value
from app.services.metrics_service import MetricsService, metrics
from app.utils.serialization import dumps, payload_size, try_loads

log = get_logger(__name__)

#: Longest key segment kept verbatim. Anything longer is hashed, so a 500
#: character address cannot become a 500 character Redis key.
_MAX_SEGMENT_LENGTH: Final[int] = 64


class CacheService:
    """Reads, writes and invalidates cached application payloads."""

    def __init__(
        self,
        *,
        cache: Redis | None = None,
        config: Settings | None = None,
        recorder: MetricsService | None = None,
    ) -> None:
        """Bind the cache to a client.

        Args:
            cache: Redis client. ``None`` disables caching entirely, which is
                what makes the cache an optimisation rather than a dependency.
            config: Settings instance. Defaults to the global singleton.
            recorder: Metrics registry receiving hit and miss counts.
        """
        self._cache = cache
        self.settings = config or settings
        self.metrics = recorder or metrics
        self.log = log

    # ------------------------------------------------------------------
    # Availability
    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        """Whether reads and writes actually reach Redis."""
        return self._cache is not None and self.settings.CACHE_ENABLED

    @property
    def client(self) -> Redis | None:
        """The bound Redis client, if any."""
        return self._cache

    # ------------------------------------------------------------------
    # Keys and lifetimes
    # ------------------------------------------------------------------
    def ttl_for(self, namespace: CacheNamespace | str) -> int:
        """Return how long entries in a namespace stay usable, in seconds.

        Args:
            namespace: The logical group the entry belongs to.

        Returns:
            The configured lifetime, falling back to ``CACHE_DEFAULT_TTL``.
        """
        ttls: dict[CacheNamespace, int] = {
            CacheNamespace.PROFILE: self.settings.PROFILE_CACHE_TTL_SECONDS,
            CacheNamespace.PUBLIC_PROFILE: self.settings.PROFILE_CACHE_TTL_SECONDS,
            CacheNamespace.ACCOUNT: self.settings.PROFILE_CACHE_TTL_SECONDS,
            CacheNamespace.CONVERSATION: self.settings.CONVERSATION_CACHE_TTL_SECONDS,
            CacheNamespace.CONVERSATION_LIST: self.settings.CONVERSATION_CACHE_TTL_SECONDS,
            CacheNamespace.MESSAGE_LIST: self.settings.CONVERSATION_CACHE_TTL_SECONDS,
            CacheNamespace.DASHBOARD: self.settings.HISTORY_CACHE_TTL_SECONDS,
            CacheNamespace.FAVORITES: self.settings.HISTORY_CACHE_TTL_SECONDS,
            CacheNamespace.SEARCH_HISTORY: self.settings.HISTORY_CACHE_TTL_SECONDS,
            CacheNamespace.LOCATION_HISTORY: self.settings.HISTORY_CACHE_TTL_SECONDS,
            CacheNamespace.CHAT_COMPLETION: self.settings.CHAT_CACHE_TTL_SECONDS,
            CacheNamespace.HEALTH: self.settings.HEALTH_CACHE_TTL_SECONDS,
            CacheNamespace.CONFIG: self.settings.CONFIG_CACHE_TTL_SECONDS,
        }
        if isinstance(namespace, CacheNamespace):
            return ttls.get(namespace, self.settings.CACHE_DEFAULT_TTL_SECONDS)
        return self.settings.CACHE_DEFAULT_TTL_SECONDS

    async def build_key(
        self,
        namespace: CacheNamespace | str,
        *parts: Any,
        scope: CacheScope | None = None,
        scope_id: Any = None,
    ) -> str:
        """Return the key an entry is stored under.

        Args:
            namespace: Logical group, which also selects the TTL.
            *parts: Segments identifying the entry within its namespace.
            scope: What the entry is invalidated with. When given, the scope's
                current version is folded into the key.
            scope_id: Identifier of the scope, such as a user id.

        Returns:
            The fully namespaced Redis key.
        """
        segments = [
            self.settings.REDIS_KEY_PREFIX,
            CACHE_NAMESPACE,
            str(namespace),
        ]
        if scope is not None:
            version = await self.version(scope, scope_id)
            segments.append(f"{scope}:{self._segment(scope_id)}:v{version}")
        segments.extend(self._segment(part) for part in parts if part is not None)
        return ":".join(segments)

    @staticmethod
    def _segment(part: Any) -> str:
        """Return a bounded, key-safe representation of one segment."""
        text = str(part).strip().replace(" ", "_")
        if len(text) > _MAX_SEGMENT_LENGTH:
            return hash_value(text)
        return text or "-"

    def _version_key(self, scope: CacheScope, scope_id: Any = None) -> str:
        """Return the key holding a scope's version counter."""
        return ":".join(
            (
                self.settings.REDIS_KEY_PREFIX,
                CACHE_VERSION_NAMESPACE,
                str(scope),
                self._segment(scope_id if scope_id is not None else "all"),
            )
        )

    async def version(self, scope: CacheScope, scope_id: Any = None) -> int:
        """Return the current version of a scope.

        A scope that has never been invalidated has no counter, and version
        ``0`` is used — so the first read after a deployment does not have to
        write anything.
        """
        if not self.enabled:
            return 0
        try:
            raw = await self.client.get(self._version_key(scope, scope_id))  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            self.log.debug("Cache version unavailable: {}", type(exc).__name__)
            return 0
        try:
            return int(raw) if raw is not None else 0
        except (TypeError, ValueError):
            return 0

    # ------------------------------------------------------------------
    # Reads and writes
    # ------------------------------------------------------------------
    async def get(
        self,
        key: str,
        *,
        namespace: CacheNamespace | str = CACHE_NAMESPACE,
        loader: Callable[[Any], Any] | None = None,
    ) -> Any | None:
        """Return a cached value, or ``None`` on a miss.

        Args:
            key: Key from :meth:`build_key`.
            namespace: Namespace the hit or miss is counted against.
            loader: Optional validator rebuilding the domain object from the
                decoded payload. A payload the loader rejects is treated as a
                miss and dropped, so a schema change cannot poison the cache.

        Returns:
            The cached value, or ``None`` when absent or unreadable.
        """
        if not self.enabled:
            return None

        try:
            raw = await self.client.get(key)  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            self.log.warning("Cache read failed for {}: {}", key, type(exc).__name__)
            self.metrics.record_cache_error(str(namespace))
            self.metrics.record_cache_miss(str(namespace))
            return None

        if raw is None:
            self.metrics.record_cache_miss(str(namespace))
            self.log.debug("Cache miss ({}) {}", namespace, key)
            return None

        if raw == CACHE_NULL_SENTINEL:
            self.metrics.record_cache_hit(str(namespace))
            self.log.debug("Cache hit ({}) {} [absent]", namespace, key)
            return None

        payload = try_loads(raw)
        if payload is None:
            self.metrics.record_cache_miss(str(namespace))
            await self.delete(key)
            return None

        if loader is not None:
            try:
                payload = loader(payload)
            except Exception as exc:
                self.log.warning(
                    "Discarding an unreadable cache entry at {}: {}", key, type(exc).__name__
                )
                self.metrics.record_cache_miss(str(namespace))
                await self.delete(key)
                return None

        self.metrics.record_cache_hit(str(namespace))
        self.log.debug("Cache hit ({}) {}", namespace, key)
        return payload

    async def set(
        self,
        key: str,
        value: Any,
        *,
        namespace: CacheNamespace | str = CACHE_NAMESPACE,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Store a value under ``key``.

        Args:
            key: Key from :meth:`build_key`.
            value: Any value the serializer understands. ``None`` is stored as
                a sentinel so a known absence can be served from the cache.
            namespace: Namespace deciding the default TTL, and counted against.
            ttl_seconds: Override for the namespace's lifetime.

        Returns:
            Whether the entry was written.
        """
        if not self.enabled:
            return False

        ttl = ttl_seconds if ttl_seconds is not None else self.ttl_for(namespace)
        if value is None:
            payload = CACHE_NULL_SENTINEL
        else:
            try:
                payload = dumps(value)
            except TypeError as exc:
                self.log.warning("Refusing to cache {}: {}", key, exc)
                return False
            if payload_size(payload) > CACHE_MAX_VALUE_BYTES:
                self.log.info("Skipping an oversized cache entry at {}", key)
                return False

        try:
            await self.client.set(key, payload, ex=ttl)  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            self.log.warning("Cache write failed for {}: {}", key, type(exc).__name__)
            self.metrics.record_cache_error(str(namespace))
            return False

        self.metrics.record_cache_write(str(namespace))
        return True

    async def get_or_set(
        self,
        key: str,
        factory: Callable[[], Awaitable[Any]],
        *,
        namespace: CacheNamespace | str = CACHE_NAMESPACE,
        ttl_seconds: int | None = None,
        loader: Callable[[Any], Any] | None = None,
        cache_none: bool = True,
    ) -> Any:
        """Return a cached value, computing and storing it on a miss.

        Args:
            key: Key from :meth:`build_key`.
            factory: Coroutine producing the value when the cache misses.
            namespace: Namespace deciding the TTL and receiving the counters.
            ttl_seconds: Override for the namespace's lifetime.
            loader: Validator rebuilding the domain object from the payload.
            cache_none: Whether a ``None`` result is worth remembering.

        Returns:
            The cached or freshly computed value.
        """
        if not self.enabled:
            return await factory()

        cached = await self.get(key, namespace=namespace, loader=loader)
        if cached is not None:
            return cached

        if await self._is_cached_absence(key):
            return None

        value = await factory()
        if value is not None or cache_none:
            await self.set(key, value, namespace=namespace, ttl_seconds=ttl_seconds)
        return value

    async def _is_cached_absence(self, key: str) -> bool:
        """Return whether the key holds a remembered "no such thing"."""
        if not self.enabled:
            return False
        try:
            raw = await self.client.get(key)  # type: ignore[union-attr]
        except (RedisError, OSError):
            return False
        return raw == CACHE_NULL_SENTINEL

    # ------------------------------------------------------------------
    # Invalidation
    # ------------------------------------------------------------------
    async def delete(self, *keys: str, namespace: CacheNamespace | str = CACHE_NAMESPACE) -> int:
        """Delete specific entries, returning how many were removed."""
        if not self.enabled or not keys:
            return 0
        try:
            removed = int(await self.client.delete(*keys))  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            self.log.warning("Cache delete failed: {}", type(exc).__name__)
            self.metrics.record_cache_error(str(namespace))
            return 0
        if removed:
            self.metrics.record_cache_invalidation(str(namespace), removed)
        return removed

    async def invalidate(self, scope: CacheScope, scope_id: Any = None) -> int:
        """Invalidate everything cached under a scope.

        The scope's version counter is incremented, which orphans every key
        built from it. The orphans are never read again and expire on their own
        TTL, so no scan is needed and no request pays for the invalidation.

        Args:
            scope: What is being invalidated.
            scope_id: Identifier within the scope, such as a user id.

        Returns:
            The new version, or ``0`` when the cache is unavailable.
        """
        if not self.enabled:
            return 0
        key = self._version_key(scope, scope_id)
        try:
            version = int(await self.client.incr(key))  # type: ignore[union-attr]
            await self.client.expire(key, CACHE_VERSION_TTL_SECONDS)  # type: ignore[union-attr]
        except (RedisError, OSError) as exc:
            self.log.warning("Cache invalidation failed for {}: {}", key, type(exc).__name__)
            self.metrics.record_cache_error(str(scope))
            return 0
        self.metrics.record_cache_invalidation(str(scope))
        self.log.info(
            "Invalidated the {} cache scope for {} (version {})", scope, scope_id, version
        )
        return version

    async def invalidate_user(self, user_id: uuid.UUID | str) -> int:
        """Invalidate every payload cached for one account."""
        return await self.invalidate(CacheScope.USER, user_id)

    async def clear_namespace(self, namespace: CacheNamespace | str) -> int:
        """Delete every entry in a namespace.

        Unlike :meth:`invalidate` this scans, so it is meant for an operator
        purging a namespace by hand rather than for the request path.

        Args:
            namespace: Namespace to empty.

        Returns:
            The number of entries removed.
        """
        if not self.enabled:
            return 0
        pattern = ":".join((self.settings.REDIS_KEY_PREFIX, CACHE_NAMESPACE, str(namespace), "*"))
        removed = 0
        batch: list[str] = []
        try:
            async for key in self.client.scan_iter(match=pattern, count=256):  # type: ignore[union-attr]
                batch.append(key)
                if len(batch) >= 256:
                    removed += await self.delete(*batch, namespace=namespace)
                    batch.clear()
            if batch:
                removed += await self.delete(*batch, namespace=namespace)
        except (RedisError, OSError) as exc:
            self.log.warning("Cache clear failed for {}: {}", namespace, type(exc).__name__)
            self.metrics.record_cache_error(str(namespace))
        self.log.info("Cleared {} entr(ies) from the {} cache", removed, namespace)
        return removed

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def stats(self) -> dict[str, Any]:
        """Return what is currently cached, per namespace.

        The counts come from a scan and are therefore a snapshot rather than a
        live figure; they answer "is anything in there at all", which is the
        question an operator actually asks.
        """
        report: dict[str, Any] = {
            "enabled": self.enabled,
            "default_ttl_seconds": self.settings.CACHE_DEFAULT_TTL_SECONDS,
            "namespaces": {},
        }
        if not self.enabled:
            return report

        for namespace in CacheNamespace:
            pattern = ":".join(
                (self.settings.REDIS_KEY_PREFIX, CACHE_NAMESPACE, str(namespace), "*")
            )
            entries = 0
            try:
                async for _ in self.client.scan_iter(match=pattern, count=256):  # type: ignore[union-attr]
                    entries += 1
            except (RedisError, OSError):
                report["namespaces"][str(namespace)] = {"entries": 0, "error": "unavailable"}
                continue
            report["namespaces"][str(namespace)] = {
                "entries": entries,
                "ttl_seconds": self.ttl_for(namespace),
            }
        return report


__all__ = ["CacheService"]
