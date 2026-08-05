"""Data access for :class:`~app.models.search_history.SearchHistory`."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import delete, func, select

from app.common.enums import SearchType
from app.models.search_history import SearchHistory
from app.repositories.base import BaseRepository, Filters
from app.repositories.filters import FilterCondition, FilterOperator
from app.schemas.pagination import Page, PaginationParams, SortOrder
from app.utils.geo import bounding_box


class SearchHistoryRepository(BaseRepository[SearchHistory]):
    """Queries scoped to a user's search history."""

    model = SearchHistory
    searchable_fields: ClassVar[tuple[str, ...]] = ("query",)
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "conversation_id",
        "query",
        "search_type",
        "provider",
        "cached",
        "created_at",
        "latitude",
        "longitude",
        "radius_meters",
    }
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "query",
        "search_type",
        "duration_ms",
        "result_count",
    }

    async def record(
        self,
        user_id: uuid.UUID,
        *,
        query: str,
        search_type: SearchType = SearchType.WEB,
        latitude: Decimal | float | None = None,
        longitude: Decimal | float | None = None,
    ) -> SearchHistory:
        """Append an entry to a user's history.

        Args:
            user_id: User who issued the query.
            query: Raw query text.
            search_type: Category of search performed.
            latitude: Optional latitude the search was anchored to.
            longitude: Optional longitude the search was anchored to.

        Returns:
            The persisted history entry.
        """
        return await self.create(
            user_id=user_id,
            query=query.strip(),
            search_type=search_type,
            latitude=latitude,
            longitude=longitude,
        )

    async def record_web_search(
        self,
        user_id: uuid.UUID,
        *,
        query: str,
        search_type: SearchType,
        provider: str | None,
        result_count: int,
        duration_ms: int,
        cached: bool,
        conversation_id: uuid.UUID | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        radius_meters: int | None = None,
    ) -> SearchHistory:
        """Record one search, with what it cost and what it returned.

        Args:
            user_id: User who issued the query.
            query: The query that was searched.
            search_type: Category the query was classified into.
            provider: Provider that answered.
            result_count: Number of results kept.
            duration_ms: Wall-clock duration of the search.
            cached: Whether the results came from the cache.
            conversation_id: Conversation the search belonged to, if any.
            latitude: Latitude the search was centred on, for location searches.
            longitude: Longitude the search was centred on.
            radius_meters: Radius that was searched.

        Returns:
            The persisted history entry.
        """
        return await self.create(
            user_id=user_id,
            query=query.strip(),
            search_type=search_type,
            provider=provider,
            result_count=max(result_count, 0),
            duration_ms=max(duration_ms, 0),
            cached=cached,
            conversation_id=conversation_id,
            latitude=latitude,
            longitude=longitude,
            radius_meters=radius_meters,
        )

    async def count_cached(self, user_id: uuid.UUID) -> int:
        """Return how many of a user's searches were served from the cache."""
        return await self.count(filters={"user_id": user_id, "cached": True})

    async def list_for_user(
        self, user_id: uuid.UUID, params: PaginationParams, *, filters: Filters = None
    ) -> Page[SearchHistory]:
        """Return a page of a user's history, newest first by default.

        Args:
            user_id: Owner whose history to list.
            params: Validated pagination parameters.
            filters: Extra equality filters merged with the ownership filter.

        Returns:
            A page of history entries.
        """
        combined: dict[str, Any] = {"user_id": user_id}
        if isinstance(filters, dict):
            combined |= filters
        return await self.paginate(params, filters=combined)

    async def filtered_page(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        term: str | None = None,
        search_types: Sequence[SearchType] | None = None,
        provider: str | None = None,
        cached: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> Page[SearchHistory]:
        """Return a page of a user's history under arbitrary filters.

        The equality filters the base repository offers cannot express "one of
        these types" or "between these dates", which is what a history screen
        actually asks for, so the statement is built here.

        Args:
            user_id: Owner whose history to read.
            params: Validated pagination parameters.
            term: Free-text term matched against the query text.
            search_types: Keep only these kinds of search.
            provider: Keep only entries answered by this provider.
            cached: Keep only cached or uncached entries.
            since: Keep only entries recorded at or after this instant.
            until: Keep only entries recorded at or before this instant.

        Returns:
            A page of history entries, newest first unless ``sort_by`` says
            otherwise.
        """
        conditions = [SearchHistory.user_id == user_id]
        if search_types:
            conditions.append(SearchHistory.search_type.in_(list(search_types)))
        if provider:
            conditions.append(SearchHistory.provider == provider)
        if cached is not None:
            conditions.append(SearchHistory.cached.is_(cached))
        if since is not None:
            conditions.append(SearchHistory.created_at >= since)
        if until is not None:
            conditions.append(SearchHistory.created_at <= until)
        if term and (cleaned := term.strip()):
            conditions.append(SearchHistory.query.ilike(f"%{cleaned}%"))

        base = select(SearchHistory).where(*conditions)
        total = int(
            (
                await self.session.execute(select(func.count()).select_from(base.subquery()))
            ).scalar_one()
        )
        statement = self._apply_sort(base, params).limit(params.limit).offset(params.offset)
        result = await self.session.execute(statement)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    def _apply_sort(self, statement: Any, params: PaginationParams) -> Any:
        """Order a history statement, defaulting to newest first."""
        column = getattr(SearchHistory, params.sort_by, None) if params.sort_by else None
        if column is None:
            return statement.order_by(SearchHistory.created_at.desc())
        return statement.order_by(
            column.asc() if params.sort_order is SortOrder.ASC else column.desc()
        )

    async def get_for_user(self, entry_id: uuid.UUID, user_id: uuid.UUID) -> SearchHistory | None:
        """Return a history entry only if it belongs to ``user_id``.

        Args:
            entry_id: Entry to fetch.
            user_id: Expected owner.

        Returns:
            The entry, or ``None`` when missing or owned by someone else.
        """
        statement = select(SearchHistory).where(
            SearchHistory.id == entry_id, SearchHistory.user_id == user_id
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def delete_for_user(self, entry_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Delete one history entry belonging to a user.

        Args:
            entry_id: Entry to delete.
            user_id: Expected owner.

        Returns:
            ``True`` when an entry was deleted.
        """
        entry = await self.get_for_user(entry_id, user_id)
        if entry is None:
            return False
        await self.delete(entry)
        return True

    async def search_for_user(
        self, user_id: uuid.UUID, term: str, params: PaginationParams
    ) -> Page[SearchHistory]:
        """Return a page of the user's history entries matching ``term``.

        Args:
            user_id: Owner whose history to search.
            term: Free-text term matched against the query text.
            params: Validated pagination parameters.

        Returns:
            A page of matching entries.
        """
        return await self.search(term, params, filters={"user_id": user_id})

    async def recent(self, user_id: uuid.UUID, limit: int = 10) -> Sequence[SearchHistory]:
        """Return a user's most recent history entries.

        Args:
            user_id: Owner whose history to read.
            limit: Maximum number of entries.

        Returns:
            The newest entries first.
        """
        return await self.list(filters={"user_id": user_id}, limit=limit)

    async def distinct_queries(self, user_id: uuid.UUID, limit: int = 10) -> list[str]:
        """Return a user's most frequently issued queries.

        Args:
            user_id: Owner whose history to summarise.
            limit: Maximum number of distinct queries.

        Returns:
            Query strings ordered by descending frequency.
        """
        statement = (
            select(SearchHistory.query, func.count(SearchHistory.id).label("hits"))
            .where(SearchHistory.user_id == user_id)
            .group_by(SearchHistory.query)
            .order_by(func.count(SearchHistory.id).desc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return [row[0] for row in result.all()]

    async def count_by_type(self, user_id: uuid.UUID) -> dict[SearchType, int]:
        """Return the number of history entries per search type.

        Args:
            user_id: Owner whose history to summarise.

        Returns:
            A mapping of search type to entry count, omitting unused types.
        """
        statement = (
            select(SearchHistory.search_type, func.count(SearchHistory.id))
            .where(SearchHistory.user_id == user_id)
            .group_by(SearchHistory.search_type)
        )
        result = await self.session.execute(statement)
        return {SearchType(row[0]): int(row[1]) for row in result.all()}

    async def nearby(
        self,
        latitude: float,
        longitude: float,
        radius_km: float,
        params: PaginationParams,
        *,
        user_id: uuid.UUID | None = None,
    ) -> Page[SearchHistory]:
        """Return history entries anchored inside a bounding box.

        The box is an index-friendly approximation of a radius search; exact
        distance ranking belongs to the geospatial feature milestone.

        Args:
            latitude: Centre latitude in decimal degrees.
            longitude: Centre longitude in decimal degrees.
            radius_km: Search radius in kilometres.
            params: Validated pagination parameters.
            user_id: When given, restrict results to that user.

        Returns:
            A page of entries inside the bounding box.
        """
        box = bounding_box(latitude, longitude, radius_km)
        conditions = [
            FilterCondition(
                "latitude", FilterOperator.BETWEEN, (box.min_latitude, box.max_latitude)
            ),
            FilterCondition(
                "longitude", FilterOperator.BETWEEN, (box.min_longitude, box.max_longitude)
            ),
        ]
        if user_id is not None:
            conditions.append(FilterCondition("user_id", FilterOperator.EQ, user_id))
        return await self.paginate(params, filters=conditions)

    async def delete_older_than(self, cutoff: datetime, *, user_id: uuid.UUID | None = None) -> int:
        """Delete history entries created before ``cutoff``.

        Args:
            cutoff: Entries created strictly before this instant are removed.
            user_id: When given, restrict the purge to that user.

        Returns:
            The number of deleted rows.
        """
        statement = delete(SearchHistory).where(SearchHistory.created_at < cutoff)
        if user_id is not None:
            statement = statement.where(SearchHistory.user_id == user_id)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def clear_for_user(self, user_id: uuid.UUID) -> int:
        """Delete a user's entire history and return the number of rows removed."""
        return await self.delete_where(user_id=user_id)


__all__ = ["SearchHistoryRepository"]
