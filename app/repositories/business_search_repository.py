"""Data access for :class:`~app.models.business_search.BusinessSearch`."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, ClassVar

from app.common.enums import CacheProvider
from app.models.business_search import BusinessSearch
from app.repositories.cache import BaseCacheRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.geo import normalize_coordinate


class BusinessSearchRepository(BaseCacheRepository[BusinessSearch]):
    """Cached provider responses for business searches."""

    model = BusinessSearch
    searchable_fields: ClassVar[tuple[str, ...]] = ("query",)
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "expires_at", "query", "provider"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "query",
        "provider",
        "latitude",
        "longitude",
        "expires_at",
        "created_at",
    }
    #: Business listings change slowly; a 6-hour window keeps them fresh enough.
    default_ttl_seconds: int = 6 * 3600

    @staticmethod
    def cache_key_for(
        query: str,
        *,
        provider: str | CacheProvider,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> str:
        """Return the cache key identifying a business-search lookup.

        Args:
            query: Search query.
            provider: Provider that answers the query.
            latitude: Optional latitude the search is anchored to.
            longitude: Optional longitude the search is anchored to.

        Returns:
            The deterministic cache key.
        """
        return BusinessSearchRepository.build_cache_key(
            str(provider),
            query,
            normalize_coordinate(latitude),
            normalize_coordinate(longitude),
        )

    async def get_cached(
        self,
        query: str,
        *,
        provider: str | CacheProvider,
        latitude: float | None = None,
        longitude: float | None = None,
        now: datetime | None = None,
    ) -> BusinessSearch | None:
        """Return a fresh cached response for a lookup, if one exists.

        Args:
            query: Search query.
            provider: Provider that answers the query.
            latitude: Optional latitude the search is anchored to.
            longitude: Optional longitude the search is anchored to.
            now: Instant used to evaluate the expiry.

        Returns:
            The cached row, or ``None`` when absent or stale.
        """
        key = self.cache_key_for(query, provider=provider, latitude=latitude, longitude=longitude)
        return await self.get_valid(key, now=now)

    async def store_response(
        self,
        query: str,
        *,
        provider: str | CacheProvider,
        response_json: dict[str, Any],
        latitude: float | None = None,
        longitude: float | None = None,
        result_count: int | None = None,
        ttl_seconds: int | None = None,
        expires_at: datetime | None = None,
    ) -> BusinessSearch:
        """Cache a provider response for a business search.

        Args:
            query: Search query the response answers.
            provider: Provider that produced the response.
            response_json: Raw provider payload.
            latitude: Optional latitude the search was anchored to.
            longitude: Optional longitude the search was anchored to.
            result_count: Number of results in the payload; inferred from a
                top-level ``results`` list when omitted.
            ttl_seconds: Lifetime of the entry.
            expires_at: Explicit expiry instant, overriding ``ttl_seconds``.

        Returns:
            The stored cache row.
        """
        key = self.cache_key_for(query, provider=provider, latitude=latitude, longitude=longitude)
        return await self.store(
            key,
            ttl_seconds=ttl_seconds,
            expires_at=expires_at,
            query=query.strip(),
            provider=str(provider),
            response_json=response_json,
            latitude=normalize_coordinate(latitude),
            longitude=normalize_coordinate(longitude),
            result_count=(
                result_count if result_count is not None else _infer_result_count(response_json)
            ),
        )

    async def list_for_provider(
        self, provider: str | CacheProvider, params: PaginationParams
    ) -> Page[BusinessSearch]:
        """Return a page of the entries cached for a provider.

        Args:
            provider: Provider whose entries to list.
            params: Validated pagination parameters.

        Returns:
            A page of cache rows.
        """
        return await self.paginate(params, filters={"provider": str(provider)})

    async def bulk_store(self, entries: Sequence[dict[str, Any]]) -> Sequence[BusinessSearch]:
        """Insert several cache rows in one flush.

        Each entry must already carry ``cache_key`` and ``expires_at``; use
        :meth:`store_response` for the single-entry path that derives them.

        Args:
            entries: Fully specified cache rows.

        Returns:
            The persisted rows.
        """
        return await self.bulk_create(entries)


def _infer_result_count(payload: dict[str, Any]) -> int:
    """Return the number of results carried by a provider payload.

    Args:
        payload: Raw provider response.

    Returns:
        The length of a top-level ``results`` or ``elements`` list, else ``0``.
    """
    for key in ("results", "elements", "items", "features"):
        value = payload.get(key)
        if isinstance(value, list):
            return len(value)
    return 0


__all__ = ["BusinessSearchRepository"]
