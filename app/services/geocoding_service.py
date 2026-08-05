"""Forward geocoding: addresses and place names into coordinates.

Sits between the callers and Nominatim, adding two layers of caching. Redis
absorbs repeats within a deployment; the ``location_cache`` table keeps a
durable copy so a restart, or a second instance, does not re-ask the geocoder
for something already resolved.
"""

from __future__ import annotations

import time

from app.core.config import Settings
from app.core.constants import NOMINATIM_PROVIDER
from app.core.exceptions import LocationNotFoundError
from app.repositories.location_cache_repository import LocationCacheRepository
from app.schemas.location import LocationResponse, osm_url_for_point
from app.services.base import BaseService
from app.services.location_cache_service import LocationCacheService
from app.services.nominatim_service import NominatimService


class _GeocodingBase(BaseService):
    """Shared wiring for the two directions of geocoding.

    Forward and reverse resolution are different questions with different
    caches keyed differently, so they stay separate services — but they hold
    exactly the same three collaborators, and one constructor is easier to keep
    correct than two identical ones.
    """

    def __init__(
        self,
        *,
        provider: NominatimService,
        location_cache: LocationCacheService,
        store: LocationCacheRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its provider and its two caches.

        Args:
            provider: The geocoder client.
            location_cache: Redis cache for recent lookups.
            store: Durable cache table surviving restarts.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=store.session, config=config)
        self.provider = provider
        self.location_cache = location_cache
        self.store = store


class GeocodingService(_GeocodingBase):
    """Resolves addresses into coordinates."""

    async def geocode(
        self, address: str, *, limit: int = 1, country_code: str | None = None
    ) -> list[LocationResponse]:
        """Resolve an address into candidate places.

        Args:
            address: Address or place name to resolve.
            limit: Maximum candidates to return.
            country_code: ISO 3166-1 alpha-2 code to bias towards.

        Returns:
            The candidates, best first; empty when nothing matched.

        Raises:
            MapsUnavailableError: If the geocoder is not configured.
            GeocodingTimeoutError: If it did not answer in time.
            GeocodingRateLimitError: If the usage policy limit was hit.
            GeocodingError: If it rejected or failed the request.
        """
        started = time.perf_counter()
        key = self.location_cache.geocode_key(address, country_code=country_code, limit=limit)

        if (cached := await self.location_cache.get_locations(key)) is not None:
            self.log.info("Geocode cache hit (address={!r}, results={})", address, len(cached))
            return [location.model_copy(update={"cached": True}) for location in cached]

        if (stored := await self._from_store(address)) is not None:
            self.log.info("Geocode table hit (address={!r})", address)
            await self.location_cache.set_locations(
                key, [stored], ttl_seconds=self.settings.GEOCODE_CACHE_TTL_SECONDS
            )
            return [stored.model_copy(update={"cached": True})]

        results = await self.provider.geocode(address, limit=limit, country_code=country_code)
        await self.location_cache.set_locations(
            key, results, ttl_seconds=self.settings.GEOCODE_CACHE_TTL_SECONDS
        )
        if results:
            await self._to_store(address, results[0])

        self.log.info(
            "Geocoded {!r} to {} result(s) in {:.0f}ms",
            address,
            len(results),
            (time.perf_counter() - started) * 1000,
        )
        return results

    async def geocode_one(
        self, address: str, *, country_code: str | None = None
    ) -> LocationResponse:
        """Resolve an address into exactly one place.

        Args:
            address: Address or place name to resolve.
            country_code: ISO 3166-1 alpha-2 code to bias towards.

        Returns:
            The best match.

        Raises:
            LocationNotFoundError: If nothing matched.
        """
        results = await self.geocode(address, limit=1, country_code=country_code)
        if not results:
            raise LocationNotFoundError(f"No location matched '{address}'.")
        return results[0]

    async def search(
        self,
        query: str,
        *,
        limit: int = 5,
        latitude: float | None = None,
        longitude: float | None = None,
        country_code: str | None = None,
    ) -> list[LocationResponse]:
        """Search for places matching free text.

        Biased searches are not cached: the same words near two different points
        are two different questions, and caching them under one key would return
        the wrong city.

        Args:
            query: What to look for.
            limit: Maximum results to return.
            latitude: Latitude to bias results towards.
            longitude: Longitude to bias results towards.
            country_code: ISO 3166-1 alpha-2 code to restrict to.

        Returns:
            The matching places, best first.
        """
        if latitude is None or longitude is None:
            return await self.geocode(query, limit=limit, country_code=country_code)

        started = time.perf_counter()
        results = await self.provider.search_places(
            query,
            limit=limit,
            latitude=latitude,
            longitude=longitude,
            country_code=country_code,
        )
        self.log.info(
            "Place search {!r} near ({}, {}) returned {} in {:.0f}ms",
            query,
            latitude,
            longitude,
            len(results),
            (time.perf_counter() - started) * 1000,
        )
        return results

    # ------------------------------------------------------------------
    # Durable cache
    # ------------------------------------------------------------------
    async def _from_store(self, address: str) -> LocationResponse | None:
        """Return a still-valid row from the durable cache table, if any."""
        row = await self.store.get_by_address(address, provider=NOMINATIM_PROVIDER)
        if row is None:
            return None
        return LocationResponse(
            display_name=row.display_name or row.address,
            latitude=float(row.latitude),
            longitude=float(row.longitude),
            osm_url=osm_url_for_point(float(row.latitude), float(row.longitude)),
            provider=NOMINATIM_PROVIDER,
        )

    async def _to_store(self, address: str, location: LocationResponse) -> None:
        """Write a resolved place into the durable cache table."""
        await self.store.store_location(
            address,
            provider=NOMINATIM_PROVIDER,
            latitude=location.latitude,
            longitude=location.longitude,
            display_name=location.display_name,
            ttl_seconds=self.settings.GEOCODE_CACHE_TTL_SECONDS,
        )


class ReverseGeocodingService(_GeocodingBase):
    """Resolves coordinates into addresses."""

    async def reverse(self, latitude: float, longitude: float) -> LocationResponse:
        """Resolve a coordinate into an address.

        Args:
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The place at that point.

        Raises:
            LocationNotFoundError: If nothing is mapped there.
            MapsUnavailableError: If the geocoder is not configured.
            GeocodingTimeoutError: If it did not answer in time.
            GeocodingRateLimitError: If the usage policy limit was hit.
            GeocodingError: If it rejected or failed the request.
        """
        started = time.perf_counter()
        key = self.location_cache.reverse_key(latitude, longitude)

        if (cached := await self.location_cache.get_locations(key)) is not None:
            if not cached:
                raise LocationNotFoundError()
            self.log.info("Reverse geocode cache hit ({}, {})", latitude, longitude)
            return cached[0].model_copy(update={"cached": True})

        if (stored := await self._from_store(latitude, longitude)) is not None:
            self.log.info("Reverse geocode table hit ({}, {})", latitude, longitude)
            await self.location_cache.set_locations(
                key, [stored], ttl_seconds=self.settings.REVERSE_GEOCODE_CACHE_TTL_SECONDS
            )
            return stored.model_copy(update={"cached": True})

        location = await self.provider.reverse(latitude, longitude)
        await self.location_cache.set_locations(
            key,
            [location] if location else [],
            ttl_seconds=self.settings.REVERSE_GEOCODE_CACHE_TTL_SECONDS,
        )

        if location is None:
            self.log.info("Nothing is mapped at ({}, {})", latitude, longitude)
            raise LocationNotFoundError()

        await self._to_store(latitude, longitude, location)
        self.log.info(
            "Reverse geocoded ({}, {}) in {:.0f}ms",
            latitude,
            longitude,
            (time.perf_counter() - started) * 1000,
        )
        return location

    async def describe(self, latitude: float, longitude: float) -> LocationResponse | None:
        """Resolve a coordinate, returning ``None`` instead of raising.

        Used where an address is a nicety rather than the answer — labelling the
        centre of a nearby search, for instance — so a geocoder problem never
        fails the request that merely wanted a label.

        Args:
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The place at that point, or ``None``.
        """
        try:
            return await self.reverse(latitude, longitude)
        except Exception as exc:
            self.log.info("Could not label ({}, {}): {}", latitude, longitude, type(exc).__name__)
            return None

    # ------------------------------------------------------------------
    # Durable cache
    # ------------------------------------------------------------------
    async def _from_store(self, latitude: float, longitude: float) -> LocationResponse | None:
        """Return a still-valid row from the durable cache table, if any."""
        row = await self.store.get_by_coordinates(latitude, longitude, provider=NOMINATIM_PROVIDER)
        if row is None:
            return None
        return LocationResponse(
            display_name=row.display_name or row.address,
            latitude=float(row.latitude),
            longitude=float(row.longitude),
            address=row.address,
            osm_url=osm_url_for_point(float(row.latitude), float(row.longitude)),
            provider=NOMINATIM_PROVIDER,
        )

    async def _to_store(
        self, latitude: float, longitude: float, location: LocationResponse
    ) -> None:
        """Write a resolved place into the durable cache table."""
        await self.store.store_location(
            location.display_name,
            provider=NOMINATIM_PROVIDER,
            latitude=latitude,
            longitude=longitude,
            display_name=location.display_name,
            ttl_seconds=self.settings.REVERSE_GEOCODE_CACHE_TTL_SECONDS,
            reverse=True,
        )


__all__ = ["GeocodingService", "ReverseGeocodingService"]
