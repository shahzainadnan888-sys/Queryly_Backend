"""Data access for :class:`~app.models.favorite.Favorite`."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, ClassVar

from sqlalchemy import func, select

from app.common.enums import FavoriteType
from app.models.favorite import Favorite
from app.repositories.base import BaseRepository, Filters
from app.schemas.pagination import Page, PaginationParams


class FavoriteRepository(BaseRepository[Favorite]):
    """Queries scoped to a user's bookmarks.

    A bookmark is unique per ``(user, type, external_id)``; the helpers here
    honour that constraint so callers never have to catch an integrity error.
    """

    model = Favorite
    searchable_fields: ClassVar[tuple[str, ...]] = ("title", "external_id")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "updated_at", "title", "type"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "type",
        "external_id",
        "title",
        "created_at",
    }

    async def get_for_user(self, favorite_id: uuid.UUID, user_id: uuid.UUID) -> Favorite | None:
        """Return a bookmark only if it belongs to ``user_id``.

        Args:
            favorite_id: Bookmark to fetch.
            user_id: Expected owner.

        Returns:
            The bookmark, or ``None`` when missing or owned by someone else.
        """
        statement = self._select().where(Favorite.id == favorite_id, Favorite.user_id == user_id)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_external(
        self, user_id: uuid.UUID, favorite_type: FavoriteType, external_id: str
    ) -> Favorite | None:
        """Return the bookmark a user holds for an upstream entity.

        Args:
            user_id: Owner of the bookmark.
            favorite_type: Category of the bookmarked entity.
            external_id: Identifier in the upstream provider.

        Returns:
            The bookmark, if the user has one.
        """
        statement = self._select().where(
            Favorite.user_id == user_id,
            Favorite.type == favorite_type,
            Favorite.external_id == external_id,
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def is_favorited(
        self, user_id: uuid.UUID, favorite_type: FavoriteType, external_id: str
    ) -> bool:
        """Return whether the user already bookmarked an upstream entity."""
        return await self.exists(user_id=user_id, type=favorite_type, external_id=external_id)

    async def add_or_update(
        self,
        user_id: uuid.UUID,
        *,
        favorite_type: FavoriteType,
        external_id: str,
        title: str,
        item_metadata: dict[str, Any] | None = None,
    ) -> Favorite:
        """Create a bookmark, or refresh the existing one.

        Args:
            user_id: Owner of the bookmark.
            favorite_type: Category of the bookmarked entity.
            external_id: Identifier in the upstream provider.
            title: Display title.
            item_metadata: Provider payload stored with the bookmark.

        Returns:
            The created or updated bookmark.
        """
        existing = await self.get_by_external(user_id, favorite_type, external_id)
        metadata = item_metadata or {}
        if existing is not None:
            return await self.update(existing, title=title, item_metadata=metadata)
        return await self.create(
            user_id=user_id,
            type=favorite_type,
            external_id=external_id,
            title=title,
            item_metadata=metadata,
        )

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        favorite_type: FavoriteType | None = None,
        filters: Filters = None,
    ) -> Page[Favorite]:
        """Return a page of a user's bookmarks.

        Args:
            user_id: Owner whose bookmarks to list.
            params: Validated pagination parameters.
            favorite_type: Optional category to restrict the listing to.
            filters: Extra equality filters merged with the ownership filter.

        Returns:
            A page of bookmarks.
        """
        combined: dict[str, Any] = {"user_id": user_id}
        if favorite_type is not None:
            combined["type"] = favorite_type
        if isinstance(filters, dict):
            combined |= filters
        return await self.paginate(params, filters=combined)

    async def search_for_user(
        self, user_id: uuid.UUID, term: str, params: PaginationParams
    ) -> Page[Favorite]:
        """Return a page of the user's bookmarks matching ``term``.

        Args:
            user_id: Owner whose bookmarks to search.
            term: Free-text term matched against title and external id.
            params: Validated pagination parameters.

        Returns:
            A page of matching bookmarks.
        """
        return await self.search(term, params, filters={"user_id": user_id})

    async def count_by_type(self, user_id: uuid.UUID) -> dict[FavoriteType, int]:
        """Return the number of bookmarks per category for a user.

        Args:
            user_id: Owner whose bookmarks to summarise.

        Returns:
            A mapping of category to bookmark count, omitting unused ones.
        """
        statement = (
            select(Favorite.type, func.count(Favorite.id))
            .where(Favorite.user_id == user_id)
            .group_by(Favorite.type)
        )
        result = await self.session.execute(statement)
        return {FavoriteType(row[0]): int(row[1]) for row in result.all()}

    async def list_external_ids(
        self, user_id: uuid.UUID, favorite_type: FavoriteType
    ) -> Sequence[str]:
        """Return the upstream ids a user bookmarked in a category.

        Useful for annotating a result set with a "favourited" flag without
        issuing one query per item.

        Args:
            user_id: Owner whose bookmarks to read.
            favorite_type: Category to read.

        Returns:
            The upstream identifiers.
        """
        statement = select(Favorite.external_id).where(
            Favorite.user_id == user_id, Favorite.type == favorite_type
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def delete_for_user(self, favorite_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Delete a bookmark owned by ``user_id``.

        Args:
            favorite_id: Bookmark to delete.
            user_id: Expected owner.

        Returns:
            ``True`` when a bookmark was deleted.
        """
        favorite = await self.get_for_user(favorite_id, user_id)
        if favorite is None:
            return False
        await self.delete(favorite)
        return True

    async def delete_by_external(
        self, user_id: uuid.UUID, favorite_type: FavoriteType, external_id: str
    ) -> bool:
        """Remove the bookmark a user holds for an upstream entity.

        Args:
            user_id: Owner of the bookmark.
            favorite_type: Category of the bookmarked entity.
            external_id: Identifier in the upstream provider.

        Returns:
            ``True`` when a bookmark was deleted.
        """
        removed = await self.delete_where(
            user_id=user_id, type=favorite_type, external_id=external_id
        )
        return removed > 0

    async def clear_for_user(self, user_id: uuid.UUID) -> int:
        """Delete every bookmark of a user and return the number of rows removed."""
        return await self.delete_where(user_id=user_id)


__all__ = ["FavoriteRepository"]
