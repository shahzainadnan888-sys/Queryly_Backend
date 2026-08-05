"""The location module's public surface.

Sequences the stages the routes need — resolve, search, record — and owns the
two pieces of state that span them: what location the backend knows for a user,
and the history of what they have looked for.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime

from app.common.enums import SearchType
from app.common.places import PlaceCategory
from app.core.config import Settings
from app.core.exceptions import LocationNotFoundError
from app.models.search_history import SearchHistory
from app.models.user import User
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.user_repository import UserRepository
from app.schemas.location import (
    Coordinates,
    LocationHistoryResponse,
    LocationHistoryStats,
    LocationResponse,
    NearbyResponse,
    NearbySearchRequest,
    UserLocation,
)
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.geocoding_service import GeocodingService, ReverseGeocodingService
from app.services.history_service import MAP_SEARCH_TYPES, HistoryService
from app.services.nearby_business_service import NearbyBusinessService

#: History rows written by this module carry one of these categories, so the
#: location history can be told apart from the web-search history.
_LOCATION_SEARCH_TYPE = SearchType.MAP

#: Entries read when summarising a user's location activity. Bounded so the
#: statistics endpoint stays cheap for someone with a long history.
_STATS_SAMPLE_SIZE = 200


class LocationService(BaseService):
    """Geocoding, nearby search, user location and location history."""

    def __init__(
        self,
        *,
        geocoding: GeocodingService,
        reverse: ReverseGeocodingService,
        nearby: NearbyBusinessService,
        users: UserRepository,
        history: SearchHistoryRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the stages it sequences.

        Args:
            geocoding: Resolves addresses into coordinates.
            reverse: Resolves coordinates into addresses.
            nearby: Finds and ranks places around a point.
            users: Repository holding the user's last known location.
            history: Repository recording what was searched.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=history.session, config=config)
        self.geocoding = geocoding
        self.reverse = reverse
        self.nearby = nearby
        self.users = users
        self.history = history

    # ------------------------------------------------------------------
    # Geocoding
    # ------------------------------------------------------------------
    async def geocode(
        self, address: str, *, limit: int = 1, country_code: str | None = None
    ) -> list[LocationResponse]:
        """Resolve an address into candidate places.

        Args:
            address: Address or place name to resolve.
            limit: Maximum candidates to return.
            country_code: ISO 3166-1 alpha-2 code to bias towards.

        Returns:
            The candidates, best first.

        Raises:
            LocationNotFoundError: If nothing matched.
        """
        results = await self.geocoding.geocode(address, limit=limit, country_code=country_code)
        if not results:
            raise LocationNotFoundError(f"No location matched '{address}'.")
        return results

    async def reverse_geocode(self, latitude: float, longitude: float) -> LocationResponse:
        """Resolve a coordinate into an address.

        Args:
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The place at that point.

        Raises:
            LocationNotFoundError: If nothing is mapped there.
        """
        return await self.reverse.reverse(latitude, longitude)

    async def search_places(
        self,
        query: str,
        *,
        limit: int = 5,
        latitude: float | None = None,
        longitude: float | None = None,
        country_code: str | None = None,
    ) -> list[LocationResponse]:
        """Search for places matching free text.

        Args:
            query: What to look for.
            limit: Maximum results to return.
            latitude: Latitude to bias results towards.
            longitude: Longitude to bias results towards.
            country_code: ISO 3166-1 alpha-2 code to restrict to.

        Returns:
            The matching places, best first.
        """
        return await self.geocoding.search(
            query,
            limit=limit,
            latitude=latitude,
            longitude=longitude,
            country_code=country_code,
        )

    # ------------------------------------------------------------------
    # Nearby
    # ------------------------------------------------------------------
    async def find_nearby(
        self,
        user: User,
        request: NearbySearchRequest,
        *,
        conversation_id: uuid.UUID | None = None,
    ) -> NearbyResponse:
        """Run a nearby search for a user and record it.

        Coordinates supplied with the request become the user's known location,
        which is what lets a later message be answered without asking again.

        Args:
            user: The signed-in account.
            request: The validated nearby-search request.
            conversation_id: Conversation the search belongs to, if any.

        Returns:
            The ranked places.

        Raises:
            LocationRequiredError: If no centre could be established.
        """
        started = time.perf_counter()
        response = await self.nearby.search(request, fallback=self.known_location(user).to_point())

        if request.save_location:
            await self.remember_location(user, response.center.latitude, response.center.longitude)

        await self.record_search(
            user,
            query=request.keyword or (request.category.value if request.category else "nearby"),
            category=response.category,
            center=response.center,
            radius_meters=response.radius_meters,
            provider=response.provider,
            result_count=response.total,
            duration_ms=int((time.perf_counter() - started) * 1000),
            cached=response.cached,
            conversation_id=conversation_id,
        )
        return response

    # ------------------------------------------------------------------
    # The user's location
    # ------------------------------------------------------------------
    def known_location(self, user: User) -> UserLocation:
        """Return the location the backend currently holds for a user.

        Args:
            user: The account to read.

        Returns:
            The stored coordinates and the profile's city and country, which
            together decide whether a nearby search can run unprompted.
        """
        return UserLocation(
            latitude=float(user.last_latitude) if user.last_latitude is not None else None,
            longitude=float(user.last_longitude) if user.last_longitude is not None else None,
            updated_at=user.last_location_at,
            city=user.city,
            country=user.country,
        )

    async def remember_location(
        self, user: User, latitude: float, longitude: float
    ) -> UserLocation:
        """Record coordinates as the user's current location.

        Args:
            user: The account to update.
            latitude: Latitude in decimal degrees.
            longitude: Longitude in decimal degrees.

        Returns:
            The stored location.
        """
        await self.users.update_location(user, latitude=latitude, longitude=longitude)
        self.log.info("Recorded a location for account {}", user.id)
        return self.known_location(user)

    async def forget_location(self, user: User) -> None:
        """Clear the coordinates held for a user.

        Args:
            user: The account to update.
        """
        await self.users.clear_location(user)
        self.log.info("Cleared the location held for account {}", user.id)

    async def resolve_user_center(self, user: User) -> Coordinates | None:
        """Return the point a nearby search should default to for a user.

        Stored coordinates are used when present; otherwise the profile's city
        is geocoded, which is enough to answer "restaurants near me" for someone
        who filled in a city but has not shared a precise position.

        Args:
            user: The account to resolve.

        Returns:
            The point, or ``None`` when nothing is known.
        """
        known = self.known_location(user)
        if (point := known.to_point()) is not None:
            return point

        if not known.city:
            return None

        query = f"{known.city}, {known.country}" if known.country else known.city
        try:
            resolved = await self.geocoding.geocode_one(query)
        except Exception as exc:
            self.log.info("Could not geocode the profile city {!r}: {}", query, type(exc).__name__)
            return None
        return Coordinates(latitude=resolved.latitude, longitude=resolved.longitude)

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    async def record_search(
        self,
        user: User,
        *,
        query: str,
        category: PlaceCategory | None,
        center: Coordinates,
        radius_meters: int,
        provider: str,
        result_count: int,
        duration_ms: int,
        cached: bool,
        conversation_id: uuid.UUID | None = None,
    ) -> None:
        """Record one location search in the user's history.

        History is a convenience, so a failure to write it is logged and
        swallowed rather than losing results the user already has.

        Args:
            user: The signed-in account.
            query: What was searched for.
            category: Category the search was for.
            center: Point the search was centred on.
            radius_meters: Radius that was searched.
            provider: Provider that answered.
            result_count: Number of places returned.
            duration_ms: How long the search took.
            cached: Whether the results came from a cache.
            conversation_id: Conversation the search belongs to, if any.
        """
        try:
            await self.history.record_web_search(
                user.id,
                query=query or (category.label if category else "nearby"),
                search_type=_LOCATION_SEARCH_TYPE,
                provider=provider,
                result_count=result_count,
                duration_ms=duration_ms,
                cached=cached,
                conversation_id=conversation_id,
                latitude=center.latitude,
                longitude=center.longitude,
                radius_meters=radius_meters,
            )
        except Exception as exc:
            self.log.opt(exception=exc).error("Could not record a location search")

    @property
    def history_reader(self) -> HistoryService:
        """Return the shared history service, bound to this repository.

        The maps module and the web-search module read the same table in the
        same way, so both delegate here rather than keeping two copies of the
        paging, filtering and statistics code.
        """
        return HistoryService(history=self.history, config=self.settings)

    async def list_history(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        term: str | None = None,
        provider: str | None = None,
        cached: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> Page[SearchHistory]:
        """Return a page of the user's recorded location searches.

        Args:
            user_id: Owner whose history to read.
            params: Validated pagination parameters.
            term: Optional free-text term matched against the query.
            provider: Keep only entries answered by this provider.
            cached: Keep only cached or uncached entries.
            since: Keep only entries at or after this instant.
            until: Keep only entries at or before this instant.

        Returns:
            A page of history entries, newest first by default.
        """
        return await self.history_reader.list_for_user(
            user_id,
            params,
            search_types=MAP_SEARCH_TYPES,
            term=term,
            provider=provider,
            cached=cached,
            since=since,
            until=until,
        )

    async def delete_history_entry(self, entry_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Delete one recorded location search.

        Args:
            entry_id: Entry to delete.
            user_id: Expected owner.

        Raises:
            NotFoundError: If it is missing, owned by someone else, or is a web
                search rather than a location search.
        """
        await self.history_reader.delete_one(entry_id, user_id, search_types=MAP_SEARCH_TYPES)

    async def clear_history(self, user_id: uuid.UUID) -> int:
        """Delete every location search a user has recorded.

        The web-search history is left alone: the two are separate lists to the
        user, and clearing one should not empty the other.

        Args:
            user_id: Owner whose history to clear.

        Returns:
            The number of entries deleted.
        """
        return await self.history_reader.clear(user_id, search_types=MAP_SEARCH_TYPES)

    async def history_stats(self, user_id: uuid.UUID) -> LocationHistoryStats:
        """Return aggregate location activity for a user.

        Args:
            user_id: Account to summarise.

        Returns:
            Totals, per-category counts and the most frequent searches.
        """
        filters = {"user_id": user_id, "search_type": _LOCATION_SEARCH_TYPE}
        total = await self.history.count(filters=filters)
        cached = await self.history.count(filters=filters | {"cached": True})
        entries = await self.history.list(filters=filters, limit=_STATS_SAMPLE_SIZE)

        by_category: dict[str, int] = {}
        counts: dict[str, int] = {}
        for entry in entries:
            label = entry.query.strip() or "nearby"
            by_category[label] = by_category.get(label, 0) + 1
            counts[entry.query] = counts.get(entry.query, 0) + 1

        top = sorted(counts, key=lambda query: counts[query], reverse=True)[:5]
        return LocationHistoryStats(
            total=total, cached=cached, by_category=by_category, top_queries=top
        )

    @staticmethod
    def to_history_response(entry: SearchHistory) -> LocationHistoryResponse:
        """Render a stored history entry for the API."""
        return LocationHistoryResponse(
            id=entry.id,
            created_at=entry.created_at,
            updated_at=entry.updated_at,
            user_id=entry.user_id,
            conversation_id=entry.conversation_id,
            query=entry.query,
            search_type=entry.search_type.value,
            latitude=float(entry.latitude) if entry.latitude is not None else None,
            longitude=float(entry.longitude) if entry.longitude is not None else None,
            radius_meters=entry.radius_meters,
            provider=entry.provider,
            result_count=entry.result_count,
            duration_ms=entry.duration_ms,
            cached=entry.cached,
        )


__all__ = ["LocationService"]
