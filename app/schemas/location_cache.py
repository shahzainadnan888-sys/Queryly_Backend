"""Schemas for the geocoding cache."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import Address, CacheKey, Latitude, Longitude, Provider, TTLSeconds


class LocationCacheBase(BaseSchema):
    """Fields shared by the geocoding cache input schemas."""

    address: Address
    provider: Provider
    latitude: Latitude
    longitude: Longitude
    display_name: str | None = Field(
        default=None, max_length=500, description="Formatted address returned by the provider."
    )


class LocationCacheCreate(LocationCacheBase):
    """Payload accepted when caching a geocoding result."""

    ttl_seconds: TTLSeconds | None = Field(
        default=None, description="Lifetime of the entry; the repository default applies if unset."
    )
    expires_at: datetime | None = Field(
        default=None, description="Explicit expiry instant, overriding ``ttl_seconds``."
    )
    reverse: bool = Field(
        default=False,
        description="Whether the entry answers a reverse lookup, keyed by coordinates.",
    )


class LocationCacheCreateInternal(LocationCacheBase):
    """Repository-facing creation payload with the key and expiry resolved."""

    cache_key: CacheKey
    expires_at: datetime = Field(description="Expiry time of the cached payload, in UTC.")


class LocationCacheUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    latitude: Latitude | None = None
    longitude: Longitude | None = None
    display_name: str | None = Field(default=None, max_length=500)
    expires_at: datetime | None = None


class LocationCacheResponse(EntitySchema):
    """Public representation of a cached geocoding result."""

    address: str = Field(description="Normalised address the coordinates were resolved from.")
    provider: str = Field(description="Provider that produced the result.")
    latitude: float = Field(description="Latitude in decimal degrees.")
    longitude: float = Field(description="Longitude in decimal degrees.")
    display_name: str | None = Field(
        default=None, description="Formatted address returned by the provider."
    )
    expires_at: datetime = Field(description="Expiry time of the cached payload, in UTC.")


class LocationCacheInternal(LocationCacheResponse):
    """Full row representation, including the cache key."""

    cache_key: CacheKey


__all__ = [
    "LocationCacheBase",
    "LocationCacheCreate",
    "LocationCacheCreateInternal",
    "LocationCacheInternal",
    "LocationCacheResponse",
    "LocationCacheUpdate",
]
