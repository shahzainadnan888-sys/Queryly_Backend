"""Geocoding result cache model."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import ADDRESS_MAX_LENGTH
from app.models.base import TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import CacheRow, RequiredCoordinatesMixin, coordinate_constraints


class LocationCache(CacheRow, UUIDPrimaryKeyMixin, TimestampMixin, RequiredCoordinatesMixin):
    """A cached geocoding result mapping an address to a coordinate pair."""

    __tablename__ = "location_cache"

    address: Mapped[str] = mapped_column(
        String(ADDRESS_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Normalised address the coordinates were resolved from.",
    )
    display_name: Mapped[str | None] = mapped_column(
        String(ADDRESS_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Formatted address returned by the provider.",
    )

    __table_args__ = (
        CheckConstraint("char_length(trim(address)) > 0", name="address_not_blank"),
        *coordinate_constraints(required=True),
        Index("ix_location_cache_provider_address", "provider", "address"),
        Index("ix_location_cache_coordinates", "latitude", "longitude"),
        Index("ix_location_cache_created_at", "created_at"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the cached address."""
        return f"<LocationCache id={self.id!r} address={self.address!r}>"


__all__ = ["LocationCache"]
