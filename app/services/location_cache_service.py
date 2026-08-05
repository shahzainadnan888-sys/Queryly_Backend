"""Caching for geocoding, reverse geocoding and nearby searches.

Nominatim and Overpass are free, shared services with strict usage policies, so
not repeating a lookup is a courtesy as much as an optimisation. Results are
cached in Redis under a digest of the normalised arguments, with a TTL that
follows how fast the answer changes: an address barely moves, a coordinate's
street name changes slowly, and the shops around a point change fastest.

Coordinates are rounded before they become part of a key, so two callers a few
metres apart share one cached answer instead of each triggering a request.

Every operation fails open: a Redis outage must slow the module down, never
break it.
"""

from __future__ import annotations

import json
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.common.places import PlaceCategory
from app.core.config import Settings
from app.core.constants import (
    GEOCODE_CACHE_NAMESPACE,
    NEARBY_CACHE_NAMESPACE,
    NEARBY_CACHE_PRECISION,
    REVERSE_CACHE_PRECISION,
    REVERSE_GEOCODE_CACHE_NAMESPACE,
)
from app.core.logging import get_logger
from app.core.security import hash_value
from app.schemas.location import BusinessResult, LocationResponse
from app.services.base import BaseService

log = get_logger(__name__)

#: Marker recorded for a lookup that resolved to nothing, so a miss is cached
#: too — an unresolvable address should not be re-asked on every request.
_EMPTY_MARKER: Final[str] = "[]"


class LocationCacheService(BaseService):
    """Stores and retrieves geocoding and nearby-search results."""

    def __init__(self, *, cache: Redis | None = None, config: Settings | None = None) -> None:
        """Bind the service to a cache client.

        Args:
            cache: Redis client. When ``None`` every operation is a miss, which
                makes the cache optional rather than required.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(cache=cache, config=config)

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------
    def geocode_key(self, address: str, *, country_code: str | None, limit: int) -> str:
        """Return the key an address lookup is stored under."""
        normalised = " ".join(address.strip().lower().split())
        digest = hash_value(f"{normalised}|{(country_code or '').lower()}|{limit}")
        return self._key(GEOCODE_CACHE_NAMESPACE, digest)

    def reverse_key(self, latitude: float, longitude: float) -> str:
        """Return the key a coordinate lookup is stored under."""
        digest = hash_value(
            f"{round(latitude, REVERSE_CACHE_PRECISION)}|"
            f"{round(longitude, REVERSE_CACHE_PRECISION)}"
        )
        return self._key(REVERSE_GEOCODE_CACHE_NAMESPACE, digest)

    def nearby_key(
        self,
        category: PlaceCategory,
        *,
        latitude: float,
        longitude: float,
        radius_meters: int,
        limit: int,
    ) -> str:
        """Return the key a nearby search is stored under."""
        digest = hash_value(
            f"{category.value}|{round(latitude, NEARBY_CACHE_PRECISION)}|"
            f"{round(longitude, NEARBY_CACHE_PRECISION)}|{radius_meters}|{limit}"
        )
        return self._key(NEARBY_CACHE_NAMESPACE, digest)

    # ------------------------------------------------------------------
    # Locations
    # ------------------------------------------------------------------
    async def get_locations(self, key: str) -> list[LocationResponse] | None:
        """Return cached places, or ``None`` on a miss.

        Args:
            key: Key from :meth:`geocode_key` or :meth:`reverse_key`.

        Returns:
            The cached places — possibly an empty list, which is a cached
            "nothing found" — or ``None`` when the key is absent.
        """
        payload = await self._read(key)
        if payload is None:
            return None
        try:
            return [LocationResponse.model_validate(item) for item in payload]
        except (ValueError, TypeError):
            await self.invalidate(key)
            return None

    async def set_locations(
        self, key: str, locations: list[LocationResponse], *, ttl_seconds: int
    ) -> bool:
        """Store places under ``key``.

        Args:
            key: Key from :meth:`geocode_key` or :meth:`reverse_key`.
            locations: Places to cache; an empty list caches the miss.
            ttl_seconds: How long the entry stays usable.

        Returns:
            Whether the entry was written.
        """
        payload = [location.model_dump(mode="json") for location in locations]
        return await self._write(key, payload, ttl_seconds=ttl_seconds)

    # ------------------------------------------------------------------
    # Places
    # ------------------------------------------------------------------
    async def get_places(self, key: str) -> list[BusinessResult] | None:
        """Return cached nearby places, or ``None`` on a miss.

        Args:
            key: Key from :meth:`nearby_key`.

        Returns:
            The cached places, or ``None`` when the key is absent.
        """
        payload = await self._read(key)
        if payload is None:
            return None
        try:
            return [BusinessResult.model_validate(item) for item in payload]
        except (ValueError, TypeError):
            await self.invalidate(key)
            return None

    async def set_places(self, key: str, places: list[BusinessResult]) -> bool:
        """Store nearby places under ``key``.

        Args:
            key: Key from :meth:`nearby_key`.
            places: Places to cache.

        Returns:
            Whether the entry was written.
        """
        payload = [place.model_dump(mode="json") for place in places]
        return await self._write(key, payload, ttl_seconds=self.settings.NEARBY_CACHE_TTL_SECONDS)

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------
    async def invalidate(self, key: str) -> bool:
        """Delete one cache entry, returning whether anything was removed."""
        if not self.has_cache:
            return False
        try:
            return bool(await self.cache.delete(key))
        except (RedisError, OSError):
            return False

    async def stats(self) -> dict[str, Any]:
        """Return how many entries each namespace currently holds."""
        if not self.has_cache:
            return {"enabled": False}

        report: dict[str, Any] = {"enabled": True}
        namespaces = {
            "geocode": GEOCODE_CACHE_NAMESPACE,
            "reverse": REVERSE_GEOCODE_CACHE_NAMESPACE,
            "nearby": NEARBY_CACHE_NAMESPACE,
        }
        for name, namespace in namespaces.items():
            pattern = f"{self.settings.REDIS_KEY_PREFIX}:{namespace}:*"
            try:
                report[name] = len([key async for key in self.cache.scan_iter(pattern)])
            except (RedisError, OSError):
                report[name] = 0
                report["error"] = "unavailable"
        return report

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _key(self, namespace: str, digest: str) -> str:
        """Return a fully namespaced Redis key."""
        return f"{self.settings.REDIS_KEY_PREFIX}:{namespace}:{digest}"

    async def _read(self, key: str) -> list[Any] | None:
        """Read and decode a cached list, or return ``None`` on a miss."""
        if not self.has_cache:
            return None
        try:
            raw = await self.cache.get(key)
        except (RedisError, OSError) as exc:
            log.warning("Location cache unavailable on read: {}", type(exc).__name__)
            return None

        if raw is None:
            return None
        try:
            decoded = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("Discarding an unreadable location cache entry")
            await self.invalidate(key)
            return None
        return decoded if isinstance(decoded, list) else None

    async def _write(self, key: str, payload: list[Any], *, ttl_seconds: int) -> bool:
        """Encode and store a list under ``key``."""
        if not self.has_cache:
            return False
        try:
            await self.cache.set(key, json.dumps(payload) or _EMPTY_MARKER, ex=ttl_seconds)
        except (RedisError, OSError) as exc:
            log.warning("Location cache unavailable on write: {}", type(exc).__name__)
            return False
        return True


__all__ = ["LocationCacheService"]
