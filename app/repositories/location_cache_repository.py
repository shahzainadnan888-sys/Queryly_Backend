"""Data access for :class:`~app.models.location_cache.LocationCache`."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import ClassVar

from app.common.enums import CacheProvider
from app.models.location_cache import LocationCache
from app.repositories.cache import BaseCacheRepository
from app.utils.geo import normalize_coordinate


class LocationCacheRepository(BaseCacheRepository[LocationCache]):
    """Cached geocoding results keyed by provider and address."""

    model = LocationCache
    searchable_fields: ClassVar[tuple[str, ...]] = ("address", "display_name")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "expires_at", "address"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "address",
        "provider",
        "latitude",
        "longitude",
        "expires_at",
        "created_at",
    }
    #: Addresses rarely move; a 30-day window keeps geocoding traffic low.
    default_ttl_seconds: int = 30 * 24 * 3600

    @staticmethod
    def cache_key_for(address: str, *, provider: str | CacheProvider) -> str:
        """Return the cache key identifying a geocoding lookup.

        Args:
            address: Address that was geocoded.
            provider: Provider that resolved it.

        Returns:
            The deterministic cache key.
        """
        return LocationCacheRepository.build_cache_key(str(provider), " ".join(address.split()))

    @staticmethod
    def reverse_cache_key_for(
        latitude: float, longitude: float, *, provider: str | CacheProvider
    ) -> str:
        """Return the cache key identifying a reverse-geocoding lookup.

        Args:
            latitude: Latitude that was reverse-geocoded.
            longitude: Longitude that was reverse-geocoded.
            provider: Provider that resolved it.

        Returns:
            The deterministic cache key.
        """
        return LocationCacheRepository.build_cache_key(
            str(provider),
            "reverse",
            normalize_coordinate(latitude),
            normalize_coordinate(longitude),
        )

    async def get_by_address(
        self,
        address: str,
        *,
        provider: str | CacheProvider,
        now: datetime | None = None,
    ) -> LocationCache | None:
        """Return the fresh cached coordinates for an address, if any.

        Args:
            address: Address to resolve.
            provider: Provider whose cache to consult.
            now: Instant used to evaluate the expiry.

        Returns:
            The cached row, or ``None`` when absent or stale.
        """
        return await self.get_valid(self.cache_key_for(address, provider=provider), now=now)

    async def get_by_coordinates(
        self,
        latitude: float,
        longitude: float,
        *,
        provider: str | CacheProvider,
        now: datetime | None = None,
    ) -> LocationCache | None:
        """Return the fresh cached address for a coordinate pair, if any.

        Args:
            latitude: Latitude to resolve.
            longitude: Longitude to resolve.
            provider: Provider whose cache to consult.
            now: Instant used to evaluate the expiry.

        Returns:
            The cached row, or ``None`` when absent or stale.
        """
        key = self.reverse_cache_key_for(latitude, longitude, provider=provider)
        return await self.get_valid(key, now=now)

    async def store_location(
        self,
        address: str,
        *,
        provider: str | CacheProvider,
        latitude: Decimal | float,
        longitude: Decimal | float,
        display_name: str | None = None,
        ttl_seconds: int | None = None,
        expires_at: datetime | None = None,
        reverse: bool = False,
    ) -> LocationCache:
        """Cache a geocoding result.

        Args:
            address: Address the coordinates were resolved from.
            provider: Provider that produced the result.
            latitude: Resolved latitude.
            longitude: Resolved longitude.
            display_name: Formatted address returned by the provider.
            ttl_seconds: Lifetime of the entry.
            expires_at: Explicit expiry instant, overriding ``ttl_seconds``.
            reverse: Whether the entry answers a reverse lookup, which is keyed
                by coordinates rather than by address.

        Returns:
            The stored cache row.
        """
        key = (
            self.reverse_cache_key_for(float(latitude), float(longitude), provider=provider)
            if reverse
            else self.cache_key_for(address, provider=provider)
        )
        return await self.store(
            key,
            ttl_seconds=ttl_seconds,
            expires_at=expires_at,
            address=" ".join(address.split()),
            provider=str(provider),
            latitude=normalize_coordinate(float(latitude)),
            longitude=normalize_coordinate(float(longitude)),
            display_name=display_name,
        )


__all__ = ["LocationCacheRepository"]
