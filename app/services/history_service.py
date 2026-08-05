"""Search and location history.

Both the web-search module and the maps module record what a user looked for,
in the same table, with the same shape. Everything they need to *read* that
history — filtering, paging, statistics, deleting one entry or all of them —
lives here once, and each module supplies the search types it owns.

Which types a caller sees is not a cosmetic choice: the two histories appear as
separate lists in the product, and clearing one must never empty the other.
Every method therefore takes the type scope explicitly rather than inferring it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from app.common.enums import SearchType
from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.models.search_history import SearchHistory
from app.repositories.search_history_repository import SearchHistoryRepository
from app.schemas.pagination import Page, PaginationParams
from app.schemas.search import SearchHistoryStats
from app.services.base import BaseService

#: Search types owned by the maps module. Everything else is a web search.
MAP_SEARCH_TYPES: tuple[SearchType, ...] = (SearchType.MAP,)
#: Search types owned by the web-search module.
WEB_SEARCH_TYPES: tuple[SearchType, ...] = tuple(
    search_type for search_type in SearchType if search_type not in MAP_SEARCH_TYPES
)


class HistoryService(BaseService):
    """Reads, filters and deletes a user's recorded searches."""

    def __init__(self, *, history: SearchHistoryRepository, config: Settings | None = None) -> None:
        """Bind the service to the history repository.

        Args:
            history: Repository owning search-history persistence.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=history.session, config=config)
        self.history = history

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        search_types: Sequence[SearchType] | None = None,
        term: str | None = None,
        provider: str | None = None,
        cached: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> Page[SearchHistory]:
        """Return a page of a user's history.

        Args:
            user_id: Owner whose history to read.
            params: Validated pagination parameters.
            search_types: Kinds of search to include. ``None`` includes all.
            term: Free-text term matched against the query text.
            provider: Keep only entries answered by this provider.
            cached: Keep only cached or uncached entries.
            since: Keep only entries recorded at or after this instant.
            until: Keep only entries recorded at or before this instant.

        Returns:
            A page of history entries, newest first by default.
        """
        return await self.history.filtered_page(
            user_id,
            params,
            term=term,
            search_types=search_types,
            provider=provider,
            cached=cached,
            since=since,
            until=until,
        )

    async def get_owned(
        self,
        entry_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        search_types: Sequence[SearchType] | None = None,
    ) -> SearchHistory:
        """Return one history entry belonging to a user.

        An entry outside the requested type scope is reported as missing, so
        the location endpoints cannot be used to read the web-search history
        and the other way round.

        Args:
            entry_id: Entry to fetch.
            user_id: Expected owner.
            search_types: Kinds of search the caller is allowed to see.

        Returns:
            The entry.

        Raises:
            NotFoundError: If it is missing, owned by someone else, or of a
                type the caller did not ask for.
        """
        entry = await self.history.get_for_user(entry_id, user_id)
        if entry is None or (search_types and entry.search_type not in search_types):
            raise NotFoundError("The requested history entry was not found.")
        return entry

    async def stats(
        self, user_id: uuid.UUID, *, search_types: Sequence[SearchType] | None = None
    ) -> SearchHistoryStats:
        """Return aggregate activity for a user.

        Args:
            user_id: Account to summarise.
            search_types: Kinds of search to count. ``None`` counts all.

        Returns:
            Totals, per-type counts and the most frequent queries.
        """
        by_type = await self.history.count_by_type(user_id)
        if search_types is not None:
            by_type = {
                search_type: count
                for search_type, count in by_type.items()
                if search_type in search_types
            }
            total = sum(by_type.values())
            cached = await self._count_cached(user_id, search_types)
        else:
            total = await self.history.count(filters={"user_id": user_id})
            cached = await self.history.count_cached(user_id)

        return SearchHistoryStats(
            total=total,
            cached=cached,
            by_type=by_type,
            top_queries=await self.history.distinct_queries(user_id, limit=5),
        )

    async def _count_cached(self, user_id: uuid.UUID, search_types: Sequence[SearchType]) -> int:
        """Return how many of a user's entries of these types were cached."""
        total = 0
        for search_type in search_types:
            total += await self.history.count(
                filters={"user_id": user_id, "search_type": search_type, "cached": True}
            )
        return total

    # ------------------------------------------------------------------
    # Deletions
    # ------------------------------------------------------------------
    async def delete_one(
        self,
        entry_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        search_types: Sequence[SearchType] | None = None,
    ) -> None:
        """Delete a single history entry.

        Args:
            entry_id: Entry to delete.
            user_id: Expected owner.
            search_types: Kinds of search the caller is allowed to delete.

        Raises:
            NotFoundError: If it is missing, owned by someone else, or outside
                the type scope.
        """
        await self.get_owned(entry_id, user_id, search_types=search_types)
        await self.history.delete_for_user(entry_id, user_id)
        self.log.info("Deleted history entry {} for account {}", entry_id, user_id)

    async def clear(
        self, user_id: uuid.UUID, *, search_types: Sequence[SearchType] | None = None
    ) -> int:
        """Delete a user's history, optionally only part of it.

        Args:
            user_id: Owner whose history to clear.
            search_types: Kinds of search to remove. ``None`` removes all.

        Returns:
            The number of entries deleted.
        """
        if search_types is None:
            removed = await self.history.clear_for_user(user_id)
        else:
            removed = 0
            for search_type in search_types:
                removed += await self.history.delete_where(user_id=user_id, search_type=search_type)

        self.log.info("Cleared {} history entr(ies) for account {}", removed, user_id)
        return removed


__all__ = ["MAP_SEARCH_TYPES", "WEB_SEARCH_TYPES", "HistoryService"]
