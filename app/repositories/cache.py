"""Shared data access for the provider-backed cache tables.

:class:`BaseCacheRepository` factors out everything the business-search and
location caches have in common: deterministic key derivation, expiry-aware
reads and housekeeping.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select

from app.common.enums import CacheProvider
from app.core.security import hash_value
from app.models.mixins import CacheRow
from app.repositories.base import BaseRepository
from app.repositories.filters import FilterCondition, FilterOperator
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import expires_in, utc_now
from app.utils.geo import bounding_box


class BaseCacheRepository[ModelT: CacheRow](BaseRepository[ModelT]):
    """CRUD plus expiry handling for a cache table.

    Concrete subclasses provide the parts that make up their cache key and the
    payload columns; everything else is inherited.
    """

    #: Default lifetime applied when a caller does not supply one.
    default_ttl_seconds: int = 3600

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------
    @staticmethod
    def build_cache_key(*parts: Any) -> str:
        """Return the deterministic key identifying a cached lookup.

        Parts are lower-cased, stripped and joined before hashing so that
        cosmetic differences in the caller's input — casing, padding, ``None``
        versus empty string — resolve to the same row.

        Args:
            *parts: Values identifying the lookup, in a fixed order.

        Returns:
            The hexadecimal SHA-256 digest of the normalised parts.
        """
        normalised = "|".join("" if part is None else str(part).strip().lower() for part in parts)
        return hash_value(normalised)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    async def get_by_key(self, cache_key: str) -> ModelT | None:
        """Return a cache row by key regardless of its expiry."""
        result = await self.session.execute(self._select().where(self.model.cache_key == cache_key))
        return result.scalar_one_or_none()

    async def get_valid(self, cache_key: str, *, now: datetime | None = None) -> ModelT | None:
        """Return a cache row by key only while it is still fresh.

        Args:
            cache_key: Key produced by :meth:`build_cache_key`.
            now: Instant to compare the expiry against. Defaults to now (UTC).

        Returns:
            The cached row, or ``None`` when it is missing or expired.
        """
        statement = self._select().where(
            self.model.cache_key == cache_key,
            self.model.expires_at > (now or utc_now()),
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list_expired(
        self, *, now: datetime | None = None, limit: int = 500
    ) -> Sequence[ModelT]:
        """Return cache rows that have already expired.

        Args:
            now: Instant to compare the expiry against. Defaults to now (UTC).
            limit: Maximum number of rows to return.

        Returns:
            The expired rows.
        """
        statement = (
            self._select()
            .where(self.model.expires_at <= (now or utc_now()))
            .order_by(self.model.expires_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.scalars().all()

    async def count_valid(self, *, now: datetime | None = None) -> int:
        """Return the number of cache rows that are still fresh."""
        statement = select(func.count()).select_from(
            self._select().where(self.model.expires_at > (now or utc_now())).subquery()
        )
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    async def store(
        self,
        cache_key: str,
        *,
        ttl_seconds: int | None = None,
        expires_at: datetime | None = None,
        **values: Any,
    ) -> ModelT:
        """Insert or refresh the cache row identified by ``cache_key``.

        Args:
            cache_key: Key produced by :meth:`build_cache_key`.
            ttl_seconds: Lifetime of the entry. Ignored when ``expires_at`` is
                given; defaults to :attr:`default_ttl_seconds`.
            expires_at: Explicit expiry instant.
            **values: Payload columns to write.

        Returns:
            The stored cache row.
        """
        expiry = expires_at or expires_in(ttl_seconds or self.default_ttl_seconds)
        existing = await self.get_by_key(cache_key)
        if existing is not None:
            return await self.update(existing, expires_at=expiry, **values)
        return await self.create(cache_key=cache_key, expires_at=expiry, **values)

    async def extend(self, instance: ModelT, *, ttl_seconds: int | None = None) -> ModelT:
        """Push back the expiry of an existing cache row.

        Args:
            instance: Cache row to extend.
            ttl_seconds: New lifetime measured from now.

        Returns:
            The updated cache row.
        """
        return await self.update(
            instance, expires_at=expires_in(ttl_seconds or self.default_ttl_seconds)
        )

    # ------------------------------------------------------------------
    # Geography
    #
    # Both cache tables store coordinates and are read the same way, so the
    # bounding-box query lives here once. A subclass whose model has no
    # coordinates simply never calls it.
    # ------------------------------------------------------------------
    async def nearby(
        self,
        latitude: float,
        longitude: float,
        radius_km: float,
        params: PaginationParams,
        *,
        provider: str | CacheProvider | None = None,
    ) -> Page[ModelT]:
        """Return cached rows inside a bounding box.

        A box rather than a circle: the corners are a rounding error at these
        radii, and a box is an index range scan while a great-circle distance
        is a full scan.

        Args:
            latitude: Centre latitude in decimal degrees.
            longitude: Centre longitude in decimal degrees.
            radius_km: Search radius in kilometres.
            params: Validated pagination parameters.
            provider: Optional provider filter.

        Returns:
            A page of cached rows inside the box.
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
        if provider is not None:
            conditions.append(FilterCondition("provider", FilterOperator.EQ, str(provider)))
        return await self.paginate(params, filters=conditions)

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------
    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete every expired row and return how many were removed.

        Args:
            now: Instant to compare the expiry against. Defaults to now (UTC).

        Returns:
            The number of deleted rows.
        """
        statement = delete(self.model).where(self.model.expires_at <= (now or utc_now()))
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def invalidate(self, cache_key: str) -> bool:
        """Delete a single cache row by key.

        Args:
            cache_key: Key produced by :meth:`build_cache_key`.

        Returns:
            ``True`` when a row was deleted.
        """
        statement = delete(self.model).where(self.model.cache_key == cache_key)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0) > 0

    async def invalidate_provider(self, provider: str) -> int:
        """Delete every cache row produced by a provider.

        Args:
            provider: Provider whose entries to drop.

        Returns:
            The number of deleted rows.
        """
        return await self.delete_where(provider=provider)


__all__ = ["BaseCacheRepository"]
