"""Business search response cache model."""

from __future__ import annotations

from typing import Any

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import BUSINESS_QUERY_MAX_LENGTH
from app.models.base import TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import (
    CacheRow,
    CoordinatesMixin,
    coordinate_constraints,
    json_default,
)


class BusinessSearch(CacheRow, UUIDPrimaryKeyMixin, TimestampMixin, CoordinatesMixin):
    """A cached provider response for a business search.

    Rows are addressed by ``cache_key`` — a digest of the normalised query,
    coordinates and provider — so that lookups need a single index probe even
    though coordinates are nullable.
    """

    __tablename__ = "business_search_cache"

    query: Mapped[str] = mapped_column(
        String(BUSINESS_QUERY_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Normalised search query the response was produced for.",
    )
    response_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Raw provider response payload.",
    )
    result_count: Mapped[int] = mapped_column(
        nullable=False,
        default=0,
        server_default="0",
        doc="Number of results contained in the payload.",
    )

    __table_args__ = (
        CheckConstraint("char_length(trim(query)) > 0", name="query_not_blank"),
        CheckConstraint("result_count >= 0", name="result_count_non_negative"),
        *coordinate_constraints(),
        Index("ix_business_search_cache_provider_query", "provider", "query"),
        Index("ix_business_search_cache_coordinates", "latitude", "longitude"),
        Index("ix_business_search_cache_created_at", "created_at"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the provider and query."""
        return f"<BusinessSearch id={self.id!r} provider={self.provider!r} query={self.query!r}>"


__all__ = ["BusinessSearch"]
