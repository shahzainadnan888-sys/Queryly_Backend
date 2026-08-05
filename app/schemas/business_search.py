"""Schemas for the business-search cache."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.common import BaseSchema, CoordinatesSchema, EntitySchema
from app.schemas.fields import BusinessQuery, CacheKey, Provider, ResultCount, TTLSeconds


class BusinessSearchBase(CoordinatesSchema):
    """Fields shared by the business-search cache input schemas."""

    query: BusinessQuery
    provider: Provider


class BusinessSearchCreate(BusinessSearchBase):
    """Payload accepted when caching a provider response."""

    response_json: dict[str, Any] = Field(
        default_factory=dict, description="Raw provider response payload."
    )
    result_count: ResultCount = Field(default=0)
    ttl_seconds: TTLSeconds | None = Field(
        default=None, description="Lifetime of the entry; the repository default applies if unset."
    )
    expires_at: datetime | None = Field(
        default=None, description="Explicit expiry instant, overriding ``ttl_seconds``."
    )


class BusinessSearchCreateInternal(BusinessSearchBase):
    """Repository-facing creation payload with the key and expiry resolved."""

    cache_key: CacheKey
    response_json: dict[str, Any] = Field(default_factory=dict)
    result_count: ResultCount = Field(default=0)
    expires_at: datetime = Field(description="Expiry time of the cached payload, in UTC.")


class BusinessSearchUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    response_json: dict[str, Any] | None = None
    result_count: ResultCount | None = None
    expires_at: datetime | None = None


class BusinessSearchResponse(EntitySchema):
    """Public representation of a cached business search."""

    query: str = Field(description="Normalised search query.")
    provider: str = Field(description="Provider that produced the payload.")
    latitude: float | None = Field(default=None, description="Latitude in decimal degrees.")
    longitude: float | None = Field(default=None, description="Longitude in decimal degrees.")
    response_json: dict[str, Any] = Field(
        default_factory=dict, description="Raw provider response payload."
    )
    result_count: int = Field(ge=0, description="Number of results in the payload.")
    expires_at: datetime = Field(description="Expiry time of the cached payload, in UTC.")


class BusinessSearchInternal(BusinessSearchResponse):
    """Full row representation, including the cache key."""

    cache_key: CacheKey


__all__ = [
    "BusinessSearchBase",
    "BusinessSearchCreate",
    "BusinessSearchCreateInternal",
    "BusinessSearchInternal",
    "BusinessSearchResponse",
    "BusinessSearchUpdate",
]
