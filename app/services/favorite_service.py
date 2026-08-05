"""Bookmarks: what a user chose to keep.

A favourite is a pointer, not a copy. It records *which* entity was saved — a
place from OpenStreetMap, a search that was worth repeating, a conversation
worth returning to — together with whatever payload the provider gave at the
time, so a list can be rendered without calling that provider again.

Bookmarking the same entity twice is not an error: the second attempt refreshes
the stored title and payload. Saving a place whose phone number changed should
update the bookmark, not fail with a conflict.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.common.enums import FavoriteType
from app.core.config import Settings
from app.core.constants import (
    EXTERNAL_ID_MAX_LENGTH,
    FAVORITE_TITLE_MAX_LENGTH,
    CacheNamespace,
    CacheScope,
)
from app.core.exceptions import NotFoundError
from app.core.sanitization import sanitize_mapping, sanitize_text
from app.models.favorite import Favorite
from app.repositories.favorite_repository import FavoriteRepository
from app.schemas.favorite import (
    AddFavoriteRequest,
    FavoriteCategoryCount,
    FavoriteResponse,
    FavoriteStats,
    UpdateFavoriteRequest,
)
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.cache_service import CacheService


class FavoriteService(BaseService):
    """Adds, lists, searches and removes a user's bookmarks."""

    def __init__(
        self,
        *,
        favorites: FavoriteRepository,
        cache: CacheService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            favorites: Repository owning bookmark persistence.
            cache: Application cache holding rendered bookmark pages.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=favorites.session, config=config)
        self.favorites = favorites
        self.cache_service = cache

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    async def add(self, user_id: uuid.UUID, payload: AddFavoriteRequest) -> FavoriteResponse:
        """Bookmark an entity, or refresh an existing bookmark of it.

        Args:
            user_id: Owner of the bookmark.
            payload: Validated bookmark request.

        Returns:
            The stored bookmark.
        """
        # The title and the provider payload are echoed back to whoever reads
        # this bookmark later, so they are cleaned on the way in rather than on
        # every read.
        favorite = await self.favorites.add_or_update(
            user_id,
            favorite_type=payload.type,
            external_id=sanitize_text(payload.external_id, max_length=EXTERNAL_ID_MAX_LENGTH),
            title=sanitize_text(payload.title, max_length=FAVORITE_TITLE_MAX_LENGTH),
            item_metadata=sanitize_mapping(payload.item_metadata),
        )
        await self.invalidate(user_id)
        self.log.info(
            "Bookmarked {} {} for account {}", payload.type.value, payload.external_id, user_id
        )
        return self.to_response(favorite)

    async def update(
        self, favorite_id: uuid.UUID, user_id: uuid.UUID, payload: UpdateFavoriteRequest
    ) -> FavoriteResponse:
        """Edit a bookmark's title or stored payload.

        Args:
            favorite_id: Bookmark to edit.
            user_id: Expected owner.
            payload: Partial update; omitted fields are left untouched.

        Returns:
            The updated bookmark.

        Raises:
            NotFoundError: If it is missing or owned by someone else.
        """
        favorite = await self.get_owned(favorite_id, user_id)
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True, exclude_none=True)
        if "title" in changes:
            changes["title"] = sanitize_text(changes["title"], max_length=FAVORITE_TITLE_MAX_LENGTH)
        if "item_metadata" in changes:
            changes["item_metadata"] = sanitize_mapping(changes["item_metadata"])
        if changes:
            favorite = await self.favorites.update(favorite, **changes)
            await self.invalidate(user_id)
        return self.to_response(favorite)

    async def remove(self, favorite_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Delete one bookmark.

        Args:
            favorite_id: Bookmark to delete.
            user_id: Expected owner.

        Raises:
            NotFoundError: If it is missing or owned by someone else.
        """
        if not await self.favorites.delete_for_user(favorite_id, user_id):
            raise NotFoundError("The requested favourite was not found.")
        await self.invalidate(user_id)
        self.log.info("Removed favourite {} for account {}", favorite_id, user_id)

    async def remove_by_external(
        self, user_id: uuid.UUID, favorite_type: FavoriteType, external_id: str
    ) -> None:
        """Delete the bookmark a user holds for an upstream entity.

        This is the un-star path: a client that rendered a place knows the
        provider's identifier but not the bookmark's, and should not have to
        look one up to undo a single tap.

        Args:
            user_id: Owner of the bookmark.
            favorite_type: Category of the bookmarked entity.
            external_id: Identifier in the upstream provider.

        Raises:
            NotFoundError: If no such bookmark exists.
        """
        if not await self.favorites.delete_by_external(user_id, favorite_type, external_id):
            raise NotFoundError("The requested favourite was not found.")
        await self.invalidate(user_id)

    async def clear(self, user_id: uuid.UUID) -> int:
        """Delete every bookmark a user holds.

        Args:
            user_id: Owner whose bookmarks to clear.

        Returns:
            The number of bookmarks removed.
        """
        removed = await self.favorites.clear_for_user(user_id)
        await self.invalidate(user_id)
        self.log.info("Cleared {} favourite(s) for account {}", removed, user_id)
        return removed

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def get_owned(self, favorite_id: uuid.UUID, user_id: uuid.UUID) -> Favorite:
        """Return a bookmark belonging to a user.

        A bookmark owned by someone else is reported as missing rather than as
        forbidden, so the endpoint cannot be used to probe for identifiers.

        Args:
            favorite_id: Bookmark to fetch.
            user_id: Expected owner.

        Returns:
            The bookmark.

        Raises:
            NotFoundError: If it is missing or owned by someone else.
        """
        favorite = await self.favorites.get_for_user(favorite_id, user_id)
        if favorite is None:
            raise NotFoundError("The requested favourite was not found.")
        return favorite

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        favorite_type: FavoriteType | None = None,
        term: str | None = None,
    ) -> Page[Favorite]:
        """Return a page of a user's bookmarks.

        Args:
            user_id: Owner whose bookmarks to list.
            params: Validated pagination parameters.
            favorite_type: Optional category to restrict the listing to.
            term: Optional free-text term matched against title and identifier.

        Returns:
            A page of bookmarks.
        """
        if term:
            return await self.favorites.search_for_user(user_id, term, params)
        return await self.favorites.list_for_user(user_id, params, favorite_type=favorite_type)

    async def stats(self, user_id: uuid.UUID) -> FavoriteStats:
        """Return how many bookmarks a user holds, per category.

        Args:
            user_id: Owner to summarise.

        Returns:
            The totals, categories ordered by size.
        """
        counts = await self.favorites.count_by_type(user_id)
        categories = [
            FavoriteCategoryCount(
                type=favorite_type, label=favorite_type.value.replace("_", " "), count=count
            )
            for favorite_type, count in sorted(
                counts.items(), key=lambda item: item[1], reverse=True
            )
        ]
        return FavoriteStats(total=sum(counts.values()), categories=categories)

    # ------------------------------------------------------------------
    # Rendering and invalidation
    # ------------------------------------------------------------------
    @staticmethod
    def to_response(favorite: Favorite) -> FavoriteResponse:
        """Render a bookmark for the API."""
        return FavoriteResponse.model_validate(favorite)

    async def invalidate(self, user_id: uuid.UUID) -> None:
        """Drop everything cached for a user after a bookmark changes."""
        if self.cache_service is None:
            return
        await self.cache_service.invalidate_user(user_id)

    async def cache_key_for(self, user_id: uuid.UUID, *parts: Any) -> str | None:
        """Return the cache key a rendered bookmark page is stored under.

        Args:
            user_id: Owner the page belongs to.
            *parts: Segments identifying the page.

        Returns:
            The key, or ``None`` when caching is unavailable.
        """
        if self.cache_service is None:
            return None
        return await self.cache_service.build_key(
            CacheNamespace.FAVORITES, *parts, scope=CacheScope.USER, scope_id=user_id
        )


__all__ = ["FavoriteService"]
