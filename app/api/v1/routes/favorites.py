"""Favourites: saving businesses, places, searches and conversations."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, Query, status

from app.common.enums import FavoriteType
from app.core.constants import Tags
from app.core.dependencies import ActiveUserDep, FavoriteServiceDep, PaginationDep
from app.schemas.favorite import (
    AddFavoriteRequest,
    FavoriteDeletionResult,
    FavoriteResponse,
    FavoriteStats,
    UpdateFavoriteRequest,
)
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/favorites", tags=[Tags.FAVORITES.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}

FavoriteIdPath = Annotated[uuid.UUID, Path(description="Favourite identifier.")]
FavoriteTypeQuery = Annotated[
    FavoriteType | None, Query(description="Restrict the listing to one category.")
]


@router.post(
    "",
    response_model=APIResponse[FavoriteResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Save a favourite",
    description=(
        "Bookmarks an entity for the signed-in user: a business or place from "
        "OpenStreetMap, a search worth repeating, a conversation worth "
        "returning to, or a property, hotel or restaurant.\n\n"
        "A favourite is a **pointer, not a copy**. It stores which entity was "
        "saved — `type` plus the provider's `external_id` — along with whatever "
        "payload you pass as `metadata`, so a list can be rendered later "
        "without calling that provider again.\n\n"
        "Saving the same entity twice is not an error: the second call "
        "refreshes the title and payload. A place whose phone number changed "
        "should update the bookmark rather than fail with a conflict."
    ),
    responses=_UNAUTHORIZED,
)
async def add_favorite(
    payload: AddFavoriteRequest, user: ActiveUserDep, favorites: FavoriteServiceDep
) -> APIResponse[FavoriteResponse]:
    """Bookmark an entity for the caller."""
    favorite = await favorites.add(user.id, payload)
    return success_response(favorite, message="Favourite saved.")


@router.get(
    "",
    response_model=APIResponse[list[FavoriteResponse]],
    summary="List my favourites",
    description=(
        "Returns the signed-in user's bookmarks, newest first, with pagination "
        "metadata in `meta.pagination`.\n\n"
        "Filter with `type` to show one category, or pass `q` to match titles "
        "and provider identifiers. `sort_by` accepts `created_at`, "
        "`updated_at`, `title` and `type`."
    ),
    responses=_UNAUTHORIZED,
)
async def list_favorites(
    user: ActiveUserDep,
    favorites: FavoriteServiceDep,
    pagination: PaginationDep,
    type: FavoriteTypeQuery = None,
    q: Annotated[str | None, Query(max_length=200, description="Free-text search.")] = None,
) -> APIResponse[list[FavoriteResponse]]:
    """Return a page of the caller's bookmarks."""
    page = await favorites.list_for_user(user.id, pagination, favorite_type=type, term=q)
    return paginated_response(
        [favorites.to_response(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Favourites retrieved.",
    )


@router.get(
    "/categories",
    response_model=APIResponse[FavoriteStats],
    summary="My favourite categories",
    description=(
        "Returns how many bookmarks the signed-in user holds in each category, "
        "largest first, alongside the overall total. Categories with no "
        "bookmarks are omitted, so an empty account returns an empty list "
        "rather than a row of zeroes."
    ),
    responses=_UNAUTHORIZED,
)
async def favorite_categories(
    user: ActiveUserDep, favorites: FavoriteServiceDep
) -> APIResponse[FavoriteStats]:
    """Return per-category bookmark counts for the caller."""
    return success_response(await favorites.stats(user.id), message="Favourite counts retrieved.")


@router.get(
    "/{favorite_id}",
    response_model=APIResponse[FavoriteResponse],
    summary="Get one favourite",
    description=(
        "Returns a single bookmark owned by the signed-in user. A bookmark "
        "belonging to someone else answers `404`, not `403`, so the endpoint "
        "cannot be used to probe for identifiers."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def read_favorite(
    favorite_id: FavoriteIdPath, user: ActiveUserDep, favorites: FavoriteServiceDep
) -> APIResponse[FavoriteResponse]:
    """Return one of the caller's bookmarks."""
    favorite = await favorites.get_owned(favorite_id, user.id)
    return success_response(favorites.to_response(favorite), message="Favourite retrieved.")


@router.patch(
    "/{favorite_id}",
    response_model=APIResponse[FavoriteResponse],
    summary="Edit a favourite",
    description=(
        "Updates a bookmark's display title or stored payload. Omitted fields are left untouched."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def update_favorite(
    favorite_id: FavoriteIdPath,
    payload: UpdateFavoriteRequest,
    user: ActiveUserDep,
    favorites: FavoriteServiceDep,
) -> APIResponse[FavoriteResponse]:
    """Edit one of the caller's bookmarks."""
    favorite = await favorites.update(favorite_id, user.id, payload)
    return success_response(favorite, message="Favourite updated.")


@router.delete(
    "/{favorite_id}",
    response_model=APIResponse[None],
    summary="Remove a favourite",
    description="Deletes one bookmark. The bookmarked entity itself is untouched.",
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def remove_favorite(
    favorite_id: FavoriteIdPath, user: ActiveUserDep, favorites: FavoriteServiceDep
) -> APIResponse[None]:
    """Delete one of the caller's bookmarks."""
    await favorites.remove(favorite_id, user.id)
    return success_response(None, message="Favourite removed.")


@router.delete(
    "",
    response_model=APIResponse[FavoriteDeletionResult],
    summary="Remove favourites",
    description=(
        "Deletes bookmarks in bulk.\n\n"
        "Pass `type` and `external_id` to un-star one entity by its provider "
        "identifier — the path a client takes when the user taps a filled star "
        "and does not know the bookmark's own id. Pass neither to clear every "
        "bookmark the user holds."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def remove_favorites(
    user: ActiveUserDep,
    favorites: FavoriteServiceDep,
    type: FavoriteTypeQuery = None,
    external_id: Annotated[
        str | None, Query(max_length=255, description="Provider identifier to un-star.")
    ] = None,
) -> APIResponse[FavoriteDeletionResult]:
    """Un-star one entity, or clear every bookmark."""
    if type is not None and external_id:
        await favorites.remove_by_external(user.id, type, external_id)
        return success_response(FavoriteDeletionResult(deleted=1), message="Favourite removed.")

    removed = await favorites.clear(user.id)
    return success_response(
        FavoriteDeletionResult(deleted=removed),
        message=f"Removed {removed} favourite(s).",
    )
