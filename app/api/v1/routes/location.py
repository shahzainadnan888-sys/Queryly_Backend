"""Maps, geocoding and nearby-place endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from app.core.constants import Tags
from app.core.dependencies import ActiveUserDep, LocationServiceDep, PaginationDep
from app.schemas.location import (
    GeocodeRequest,
    LocationDeletionResult,
    LocationHistoryResponse,
    LocationHistoryStats,
    LocationResponse,
    NearbyResponse,
    NearbySearchRequest,
    PlaceSearchRequest,
    ReverseGeocodeRequest,
    UserLocation,
)
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/location", tags=[Tags.LOCATION.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_BAD_REQUEST: ResponseSpec = {status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse}}
_UPSTREAM_ERRORS: ResponseSpec = {
    status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    status.HTTP_502_BAD_GATEWAY: {"model": ErrorResponse},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    status.HTTP_504_GATEWAY_TIMEOUT: {"model": ErrorResponse},
}


@router.post(
    "/geocode",
    response_model=APIResponse[list[LocationResponse]],
    summary="Resolve an address into coordinates",
    description=(
        "Forward geocoding through Nominatim.\n\n"
        "Answers are cached twice — in Redis for the short term and in the "
        "`location_cache` table for the long term — because the geocoder is a "
        "free, shared service with a one-request-per-second policy that this "
        "client enforces.\n\n"
        "Returns the best match first; raise `limit` to see alternatives."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND | _UPSTREAM_ERRORS,
)
async def geocode(
    payload: GeocodeRequest, _: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[list[LocationResponse]]:
    """Resolve an address into coordinates."""
    results = await location.geocode(
        payload.address, limit=payload.limit, country_code=payload.country_code
    )
    return success_response(results, message="Address resolved.")


@router.post(
    "/reverse-geocode",
    response_model=APIResponse[LocationResponse],
    summary="Resolve coordinates into an address",
    description=(
        "Reverse geocoding through Nominatim: turns a latitude and longitude "
        "into a street address, city and country.\n\n"
        "Coordinates are rounded before they become a cache key, so callers a "
        "few metres apart share one answer."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND | _UPSTREAM_ERRORS,
)
async def reverse_geocode(
    payload: ReverseGeocodeRequest, _: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[LocationResponse]:
    """Resolve coordinates into an address."""
    result = await location.reverse_geocode(payload.latitude, payload.longitude)
    return success_response(result, message="Coordinates resolved.")


@router.post(
    "/search",
    response_model=APIResponse[list[LocationResponse]],
    summary="Search for a place by name",
    description=(
        "Free-text place search: `Karachi airport`, `Empress Market`, "
        "`Heathrow`.\n\n"
        "Pass coordinates to bias results towards a point — useful when a name "
        "is ambiguous across countries. This searches the *map*, not the "
        "businesses around you; for that use `/location/nearby`."
    ),
    responses=_UNAUTHORIZED | _UPSTREAM_ERRORS,
)
async def search_places(
    payload: PlaceSearchRequest, _: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[list[LocationResponse]]:
    """Search for places matching free text."""
    results = await location.search_places(
        payload.query,
        limit=payload.limit,
        latitude=payload.latitude,
        longitude=payload.longitude,
        country_code=payload.country_code,
    )
    return success_response(results, message=f"Found {len(results)} place(s).")


@router.post(
    "/nearby",
    response_model=APIResponse[NearbyResponse],
    summary="Find businesses near a point",
    description=(
        "Searches OpenStreetMap through Overpass for places of a category "
        "around a point.\n\n"
        "**Where to search.** Supply `latitude`/`longitude`, or an `address` to "
        "geocode first, or neither — in which case the location last recorded "
        "for the signed-in user is used. With none of the three available the "
        "request fails with `location_required` rather than guessing.\n\n"
        "**What to search for.** Give a `category`, or a `keyword` a category "
        'can be inferred from: `keyword="plumbing"` finds plumbers.\n\n'
        "**Ordering.** The default blends proximity, how completely each entry "
        "is described, and how established the place appears; `sort_by` can ask "
        "for plain distance, rating or name instead. `open_now` drops places "
        "whose opening hours say they are closed, while keeping those that do "
        "not say — OpenStreetMap coverage of hours is patchy.\n\n"
        "Coordinates sent here are remembered as the user's location unless "
        "`save_location` is `false`."
    ),
    responses=_UNAUTHORIZED | _BAD_REQUEST | _NOT_FOUND | _UPSTREAM_ERRORS,
)
async def find_nearby(
    payload: NearbySearchRequest, user: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[NearbyResponse]:
    """Find places of a category around a point."""
    result = await location.find_nearby(user, payload)
    message = (
        f"Found {result.total} {result.category.label if result.category else 'place'}(s) nearby."
        if result.total
        else "No matching places were found nearby."
    )
    return success_response(result, message=message)


@router.get(
    "/me",
    response_model=APIResponse[UserLocation],
    summary="Get my stored location",
    description=(
        "Returns the coordinates the backend currently holds for the signed-in "
        "user, alongside the city and country from their profile. This is what "
        "the assistant consults before asking where you are."
    ),
    responses=_UNAUTHORIZED,
)
async def read_my_location(
    user: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[UserLocation]:
    """Return the caller's stored location."""
    return success_response(location.known_location(user), message="Location retrieved.")


@router.delete(
    "/me",
    response_model=APIResponse[UserLocation],
    summary="Forget my stored location",
    description="Clears the coordinates held for the signed-in user. The profile is untouched.",
    responses=_UNAUTHORIZED,
)
async def forget_my_location(
    user: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[UserLocation]:
    """Clear the caller's stored location."""
    await location.forget_location(user)
    return success_response(location.known_location(user), message="Location cleared.")


@router.get(
    "/history",
    response_model=APIResponse[list[LocationHistoryResponse]],
    summary="List my location searches",
    description=(
        "Returns the nearby searches the signed-in user has run — what was "
        "looked for, where, within what radius, how long it took and how many "
        "places came back — newest first.\n\n"
        "This list is separate from the web-search history at "
        "`/search/history`. Pass `q` to match the query text, `provider` to "
        "keep one upstream's entries, `cached` to separate the searches that "
        "avoided a call, and `since`/`until` to bound the period."
    ),
    responses=_UNAUTHORIZED,
)
async def list_location_history(
    user: ActiveUserDep,
    location: LocationServiceDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=200, description="Free-text query search.")] = None,
    provider: Annotated[
        str | None, Query(max_length=50, description="Keep only this provider's entries.")
    ] = None,
    cached: Annotated[
        bool | None, Query(description="Keep only cached, or only uncached, entries.")
    ] = None,
    since: Annotated[
        datetime | None, Query(description="Keep only entries at or after this instant (UTC).")
    ] = None,
    until: Annotated[
        datetime | None, Query(description="Keep only entries at or before this instant (UTC).")
    ] = None,
) -> APIResponse[list[LocationHistoryResponse]]:
    """Return a page of the caller's location history."""
    page = await location.list_history(
        user.id, pagination, term=q, provider=provider, cached=cached, since=since, until=until
    )
    return paginated_response(
        [location.to_history_response(entry) for entry in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Location history retrieved.",
    )


@router.get(
    "/history/statistics",
    response_model=APIResponse[LocationHistoryStats],
    summary="My location statistics",
    description=(
        "Returns how many nearby searches were run, how many were cached, and "
        "the most frequent ones."
    ),
    responses=_UNAUTHORIZED,
)
async def location_history_statistics(
    user: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[LocationHistoryStats]:
    """Return aggregate location activity for the caller."""
    return success_response(
        await location.history_stats(user.id), message="Location statistics retrieved."
    )


@router.delete(
    "/history/{entry_id}",
    response_model=APIResponse[None],
    summary="Delete one location search",
    description=(
        "Removes a single entry from the signed-in user's location history. An "
        "entry belonging to someone else — or a web search, which lives under "
        "`/search/history` — answers `404`."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def delete_location_history_entry(
    entry_id: Annotated[uuid.UUID, Path(description="History entry identifier.")],
    user: ActiveUserDep,
    location: LocationServiceDep,
) -> APIResponse[None]:
    """Delete one entry from the caller's location history."""
    await location.delete_history_entry(entry_id, user.id)
    return success_response(None, message="History entry deleted.")


@router.delete(
    "/history",
    response_model=APIResponse[LocationDeletionResult],
    summary="Clear my location history",
    description=(
        "Deletes every nearby search the signed-in user has recorded. The "
        "web-search history and the conversations those searches informed are "
        "left untouched."
    ),
    responses=_UNAUTHORIZED,
)
async def clear_location_history(
    user: ActiveUserDep, location: LocationServiceDep
) -> APIResponse[LocationDeletionResult]:
    """Delete the caller's location history."""
    removed = await location.clear_history(user.id)
    return success_response(
        LocationDeletionResult(deleted=removed),
        message=f"Deleted {removed} history entr(ies).",
    )
