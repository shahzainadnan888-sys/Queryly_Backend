"""Caching of search results.

Two callers asking the same question a minute apart should cost one upstream
search, not two. Results are cached in Redis under a digest of the normalised
query and its parameters, with a TTL that follows the topic: news goes stale in
minutes, reference material does not.

The cache also collapses *concurrent* duplicates. Without that, ten users asking
the same question at once would all miss the cache and all call the provider. A
short-lived Redis lock makes the first caller fetch while the others wait for
the result to land.

Every cache operation fails open: a Redis outage must slow searching down, not
break it.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.common.enums import SearchType
from app.core.config import Settings
from app.core.constants import (
    SEARCH_CACHE_NAMESPACE,
    SEARCH_LOCK_NAMESPACE,
    SEARCH_LOCK_TTL_SECONDS,
)
from app.core.logging import get_logger
from app.core.security import hash_value
from app.schemas.search import SearchResult
from app.services.base import BaseService

log = get_logger(__name__)

#: How long a waiting caller polls for the leader's result before giving up.
_WAIT_TIMEOUT_SECONDS: Final[float] = 8.0
_POLL_INTERVAL_SECONDS: Final[float] = 0.2

#: Topics whose results go stale quickly.
_SHORT_LIVED: Final[frozenset[SearchType]] = frozenset(
    {SearchType.NEWS, SearchType.SPORTS, SearchType.FINANCE}
)


class SearchCacheService(BaseService):
    """Stores and retrieves search results, and de-duplicates in-flight work."""

    def __init__(self, *, cache: Redis | None = None, config: Settings | None = None) -> None:
        """Bind the service to a cache client.

        Args:
            cache: Redis client. When ``None`` every operation is a miss, which
                is what makes the cache optional rather than required.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(cache=cache, config=config)

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------
    def results_key(self, query: str, *, category: SearchType, max_results: int) -> str:
        """Return the key a search's results are stored under.

        The query is normalised — trimmed, lower-cased, whitespace collapsed —
        so cosmetic differences share a cache entry.

        Args:
            query: The search query.
            category: Topic of the search.
            max_results: Number of results requested.

        Returns:
            The fully namespaced Redis key.
        """
        normalised = " ".join(query.strip().lower().split())
        digest = hash_value(f"{category.value}|{max_results}|{normalised}")
        return f"{self.settings.REDIS_KEY_PREFIX}:{SEARCH_CACHE_NAMESPACE}:{digest}"

    def ttl_for(self, category: SearchType) -> int:
        """Return how long results for a topic stay usable, in seconds."""
        if category in _SHORT_LIVED:
            return self.settings.SEARCH_NEWS_CACHE_TTL_SECONDS
        return self.settings.SEARCH_CACHE_TTL_SECONDS

    # ------------------------------------------------------------------
    # Reads and writes
    # ------------------------------------------------------------------
    async def get(self, key: str) -> list[SearchResult] | None:
        """Return cached results, or ``None`` on a miss.

        Args:
            key: Key from :meth:`results_key`.

        Returns:
            The cached results, or ``None`` when absent or unreadable.
        """
        if not self.has_cache:
            return None

        try:
            raw = await self.cache.get(key)
        except (RedisError, OSError) as exc:
            log.warning("Search cache unavailable on read: {}", type(exc).__name__)
            return None

        if not raw:
            return None

        try:
            payload = json.loads(raw)
            return [SearchResult.model_validate(item) for item in payload]
        except (ValueError, TypeError) as exc:
            log.warning("Discarding an unreadable search cache entry: {}", type(exc).__name__)
            await self.invalidate(key)
            return None

    async def set(self, key: str, results: list[SearchResult], *, category: SearchType) -> bool:
        """Store results under ``key``.

        Args:
            key: Key from :meth:`results_key`.
            results: Results to cache.
            category: Topic, which decides the TTL.

        Returns:
            Whether the entry was written.
        """
        if not self.has_cache or not results:
            return False

        payload = json.dumps([result.model_dump(mode="json") for result in results])
        try:
            await self.cache.set(key, payload, ex=self.ttl_for(category))
        except (RedisError, OSError) as exc:
            log.warning("Search cache unavailable on write: {}", type(exc).__name__)
            return False
        return True

    async def invalidate(self, key: str) -> bool:
        """Delete one cache entry, returning whether anything was removed."""
        if not self.has_cache:
            return False
        try:
            return bool(await self.cache.delete(key))
        except (RedisError, OSError):
            return False

    # ------------------------------------------------------------------
    # Single-flight
    # ------------------------------------------------------------------
    async def acquire_lead(self, key: str) -> bool:
        """Try to become the caller that performs the search.

        Args:
            key: Key from :meth:`results_key`.

        Returns:
            ``True`` when this caller should search. A cache outage returns
            ``True`` as well: without Redis there is no way to coordinate, and
            searching twice beats not searching at all.
        """
        if not self.has_cache:
            return True
        try:
            acquired = await self.cache.set(
                self._lock_key(key), "1", ex=SEARCH_LOCK_TTL_SECONDS, nx=True
            )
        except (RedisError, OSError) as exc:
            log.warning("Search lock unavailable: {}", type(exc).__name__)
            return True
        return bool(acquired)

    async def release_lead(self, key: str) -> None:
        """Release the lock so a waiting caller can proceed immediately."""
        if not self.has_cache:
            return
        try:
            await self.cache.delete(self._lock_key(key))
        except (RedisError, OSError):
            log.debug("Could not release the search lock for {}", key)

    async def await_leader(self, key: str) -> list[SearchResult] | None:
        """Wait for another caller's identical search to land.

        Args:
            key: Key from :meth:`results_key`.

        Returns:
            The leader's results, or ``None`` when they do not arrive in time —
            in which case the caller should search itself.
        """
        deadline = time.monotonic() + _WAIT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            if (results := await self.get(key)) is not None:
                log.info("Reused an in-flight search for {}", key)
                return results
            if not await self._lock_held(key):
                return None
        log.info("Gave up waiting for an in-flight search; searching directly")
        return None

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def stats(self) -> dict[str, Any]:
        """Return how many search entries are currently cached."""
        if not self.has_cache:
            return {"enabled": False, "entries": 0}
        pattern = f"{self.settings.REDIS_KEY_PREFIX}:{SEARCH_CACHE_NAMESPACE}:*"
        try:
            entries = len([key async for key in self.cache.scan_iter(pattern)])
        except (RedisError, OSError):
            return {"enabled": True, "entries": 0, "error": "unavailable"}
        return {"enabled": True, "entries": entries}

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _lock_key(self, key: str) -> str:
        """Return the lock key guarding one cache key."""
        digest = key.rsplit(":", 1)[-1]
        return f"{self.settings.REDIS_KEY_PREFIX}:{SEARCH_LOCK_NAMESPACE}:{digest}"

    async def _lock_held(self, key: str) -> bool:
        """Return whether another caller still holds the lead."""
        if not self.has_cache:
            return False
        try:
            return bool(await self.cache.exists(self._lock_key(key)))
        except (RedisError, OSError):
            return False


__all__ = ["SearchCacheService"]
