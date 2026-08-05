"""Nearby place search.

Resolves the centre of a search, asks Overpass what is around it, ranks what
comes back, and caches the answer. The centre may arrive as coordinates, as an
address to geocode, or not at all — in which case the caller is told a location
is needed rather than being guessed at.
"""

from __future__ import annotations

import time

from app.common.places import PlaceCategory, category_from_text
from app.core.config import Settings
from app.core.constants import OVERPASS_PROVIDER
from app.core.exceptions import LocationRequiredError, PlacesError, PlacesTimeoutError
from app.repositories.business_search_repository import BusinessSearchRepository
from app.schemas.location import (
    BusinessResult,
    Coordinates,
    NearbyResponse,
    NearbySearchRequest,
    PlaceSortOrder,
)
from app.services.base import BaseService
from app.services.business_ranking_service import BusinessRankingService
from app.services.geocoding_service import GeocodingService, ReverseGeocodingService
from app.services.location_cache_service import LocationCacheService
from app.services.overpass_service import OverpassService


class NearbyBusinessService(BaseService):
    """Finds, ranks and caches places around a point."""

    def __init__(
        self,
        *,
        provider: OverpassService,
        ranking: BusinessRankingService,
        location_cache: LocationCacheService,
        geocoding: GeocodingService,
        reverse: ReverseGeocodingService,
        store: BusinessSearchRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the stages of a nearby search.

        Args:
            provider: The place provider client.
            ranking: Scores and orders results.
            location_cache: Redis cache for recent searches.
            geocoding: Resolves an address into the search centre.
            reverse: Labels the search centre with an address.
            store: Durable cache table for provider responses.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=store.session, config=config)
        self.provider = provider
        self.ranking = ranking
        self.location_cache = location_cache
        self.geocoding = geocoding
        self.reverse = reverse
        self.store = store

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------
    async def search(
        self,
        request: NearbySearchRequest,
        *,
        fallback: Coordinates | None = None,
        describe_center: bool = True,
    ) -> NearbyResponse:
        """Find places matching a request.

        Args:
            request: The validated nearby-search request.
            fallback: Coordinates to use when the request carries none, usually
                the user's last known location.
            describe_center: Whether to reverse-geocode the centre for display.

        Returns:
            The ranked places, with the centre that was used.

        Raises:
            LocationRequiredError: If no centre could be established.
            MapsUnavailableError: If the providers are not configured.
            PlacesTimeoutError: If the provider did not answer in time.
            PlacesError: If the provider rejected or failed the request.
        """
        started = time.perf_counter()
        center = await self.resolve_center(request, fallback=fallback)
        category = self.resolve_category(request)
        radius = self._clamp_radius(request.radius_meters)
        limit = min(request.limit, self.settings.NEARBY_MAX_RESULTS)

        places, cached = await self._fetch(
            category, latitude=center.latitude, longitude=center.longitude, radius=radius
        )

        if request.open_now:
            places = self.ranking.filter_open_now(places)

        ranked = self.ranking.rank(
            places,
            radius_meters=radius,
            sort_by=request.sort_by,
            limit=limit,
            keyword=request.keyword,
        )

        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        self.log.info(
            "Nearby search done (category={}, center=({}, {}), radius={}m, "
            "found={}, cached={}, duration={:.0f}ms)",
            category.value,
            center.latitude,
            center.longitude,
            radius,
            len(ranked),
            cached,
            duration_ms,
        )

        return NearbyResponse(
            category=category,
            center=center,
            radius_meters=radius,
            location=(
                await self.reverse.describe(center.latitude, center.longitude)
                if describe_center
                else None
            ),
            results=ranked,
            total=len(ranked),
            provider=OVERPASS_PROVIDER,
            cached=cached,
            duration_ms=duration_ms,
        )

    # ------------------------------------------------------------------
    # Inputs
    # ------------------------------------------------------------------
    async def resolve_center(
        self, request: NearbySearchRequest, *, fallback: Coordinates | None = None
    ) -> Coordinates:
        """Work out which point a search should be centred on.

        Explicit coordinates win, then an address to geocode, then whatever
        location is already known for the caller.

        Args:
            request: The nearby-search request.
            fallback: Coordinates to use when the request carries none.

        Returns:
            The centre of the search.

        Raises:
            LocationRequiredError: If none of the three is available.
        """
        if request.latitude is not None and request.longitude is not None:
            return Coordinates(latitude=request.latitude, longitude=request.longitude)

        if request.address:
            resolved = await self.geocoding.geocode_one(request.address)
            return Coordinates(latitude=resolved.latitude, longitude=resolved.longitude)

        if fallback is not None:
            return fallback

        raise LocationRequiredError("Share your location, or include an address, to search nearby.")

    def resolve_category(self, request: NearbySearchRequest) -> PlaceCategory:
        """Work out which category a search is for.

        Args:
            request: The nearby-search request.

        Returns:
            The explicit category, the one its keyword names, or the generic
            fallback when neither is decisive.
        """
        if request.category is not None:
            return request.category
        if request.keyword and (inferred := category_from_text(request.keyword)):
            return inferred
        return PlaceCategory.RESTAURANT

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    async def _fetch(
        self, category: PlaceCategory, *, latitude: float, longitude: float, radius: int
    ) -> tuple[list[BusinessResult], bool]:
        """Return places for a search, from the cache when possible.

        Args:
            category: Kind of place to look for.
            latitude: Centre of the search.
            longitude: Centre of the search.
            radius: How far to search.

        Returns:
            The places and whether they came from a cache.
        """
        limit = self.settings.NEARBY_MAX_RESULTS
        key = self.location_cache.nearby_key(
            category,
            latitude=latitude,
            longitude=longitude,
            radius_meters=radius,
            limit=limit,
        )

        if (cached := await self.location_cache.get_places(key)) is not None:
            self.log.info("Nearby cache hit (category={}, results={})", category.value, len(cached))
            return cached, True

        if (stored := await self._from_store(category, latitude, longitude, radius)) is not None:
            self.log.info("Nearby table hit (category={})", category.value)
            await self.location_cache.set_places(key, stored)
            return stored, True

        self.log.info("Nearby cache miss (category={}, radius={}m)", category.value, radius)
        response = await self.provider.find_nearby(
            category,
            latitude=latitude,
            longitude=longitude,
            radius_meters=radius,
            limit=limit,
        )

        await self.location_cache.set_places(key, response.results)
        await self._to_store(category, latitude, longitude, radius, response.results)
        return response.results, False

    async def _from_store(
        self, category: PlaceCategory, latitude: float, longitude: float, radius: int
    ) -> list[BusinessResult] | None:
        """Return a still-valid row from the durable cache table, if any."""
        row = await self.store.get_cached(
            self._store_query(category, radius),
            provider=OVERPASS_PROVIDER,
            latitude=latitude,
            longitude=longitude,
        )
        if row is None:
            return None
        try:
            return [
                BusinessResult.model_validate(item) for item in row.response_json.get("results", [])
            ]
        except (ValueError, TypeError):
            self.log.warning("Discarding an unreadable cached nearby response")
            return None

    async def _to_store(
        self,
        category: PlaceCategory,
        latitude: float,
        longitude: float,
        radius: int,
        results: list[BusinessResult],
    ) -> None:
        """Write a provider response into the durable cache table.

        The table is a convenience, so a failure to write it is logged and
        swallowed rather than failing a search the caller already has results
        for.
        """
        try:
            await self.store.store_response(
                self._store_query(category, radius),
                provider=OVERPASS_PROVIDER,
                response_json={"results": [place.model_dump(mode="json") for place in results]},
                latitude=latitude,
                longitude=longitude,
                result_count=len(results),
                ttl_seconds=self.settings.NEARBY_CACHE_TTL_SECONDS,
            )
        except Exception as exc:
            self.log.warning("Could not persist a nearby response: {}", type(exc).__name__)

    @staticmethod
    def _store_query(category: PlaceCategory, radius: int) -> str:
        """Return the query string a search is stored under."""
        return f"{category.value}@{radius}"

    def _clamp_radius(self, radius_meters: int) -> int:
        """Clamp a radius to the deployment's ceiling."""
        return max(50, min(radius_meters, self.settings.NEARBY_MAX_RADIUS_METERS))

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------
    async def find(
        self,
        category: PlaceCategory,
        *,
        latitude: float,
        longitude: float,
        radius_meters: int | None = None,
        limit: int | None = None,
        keyword: str | None = None,
    ) -> NearbyResponse:
        """Search for a category around a point.

        A convenience for callers that already hold coordinates — the chat
        pipeline, chiefly — rather than a validated request body.

        Args:
            category: Kind of place to look for.
            latitude: Centre of the search.
            longitude: Centre of the search.
            radius_meters: How far to search.
            limit: Maximum places to return.
            keyword: Optional text to match names against.

        Returns:
            The ranked places.
        """
        request = NearbySearchRequest(
            category=category,
            keyword=keyword,
            latitude=latitude,
            longitude=longitude,
            radius_meters=radius_meters or self.settings.NEARBY_DEFAULT_RADIUS_METERS,
            limit=limit or self.settings.NEARBY_MAX_RESULTS,
            sort_by=PlaceSortOrder.RELEVANCE,
        )
        return await self.search(request)

    async def find_or_none(
        self,
        category: PlaceCategory,
        *,
        latitude: float,
        longitude: float,
        radius_meters: int | None = None,
        limit: int | None = None,
    ) -> NearbyResponse | None:
        """Search, returning ``None`` instead of raising on a provider failure.

        Used by the chat pipeline, where a failed lookup should degrade the
        answer rather than fail the conversation.

        Args:
            category: Kind of place to look for.
            latitude: Centre of the search.
            longitude: Centre of the search.
            radius_meters: How far to search.
            limit: Maximum places to return.

        Returns:
            The ranked places, or ``None`` when the provider could not answer.
        """
        try:
            return await self.find(
                category,
                latitude=latitude,
                longitude=longitude,
                radius_meters=radius_meters,
                limit=limit,
            )
        except (PlacesError, PlacesTimeoutError) as exc:
            self.log.warning(
                "Nearby search failed ({}); answering without places", exc.error_code.value
            )
            return None


__all__ = ["NearbyBusinessService"]
