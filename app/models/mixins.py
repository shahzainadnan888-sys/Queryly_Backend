"""Reusable column mixins and column-type helpers shared by the models.

Keeping coordinate, cache and enum column definitions in one place guarantees
that every table stores the same concepts with the same precision, constraints
and index strategy.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import CheckConstraint, DateTime, Enum, Numeric, String
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.core.constants import (
    CACHE_KEY_LENGTH,
    COORDINATE_PRECISION,
    MAX_LATITUDE,
    MAX_LONGITUDE,
    MIN_LATITUDE,
    MIN_LONGITUDE,
    PROVIDER_MAX_LENGTH,
)
from app.models.base import Base
from app.utils.datetime_utils import utc_now

#: Latitude/longitude column type: 6 decimals ≈ 0.11 m at the equator.
COORDINATE_TYPE: Final[Numeric] = Numeric(precision=9, scale=COORDINATE_PRECISION)


def enum_column(enum_type: type[StrEnum], name: str) -> Enum:
    """Return a native PostgreSQL enum column type storing the member values.

    Args:
        enum_type: The :class:`~enum.StrEnum` to persist.
        name: Name of the PostgreSQL enum type.

    Returns:
        A configured SQLAlchemy :class:`~sqlalchemy.Enum` type.
    """
    return Enum(
        enum_type,
        name=name,
        native_enum=True,
        create_constraint=False,
        validate_strings=True,
        values_callable=lambda enum: [member.value for member in enum],
    )


def coordinate_constraints(*, required: bool = False) -> tuple[CheckConstraint, ...]:
    """Return the check constraints guarding a latitude/longitude pair.

    Constraint names carry no table prefix: the metadata naming convention
    (``ck_%(table_name)s_%(constraint_name)s``) prepends it.

    Args:
        required: When ``False`` the columns are nullable, so the range checks
            tolerate ``NULL`` and an extra constraint rejects a half-specified
            pair.

    Returns:
        The constraints to splice into ``__table_args__``.
    """
    null_guard = "" if required else "latitude IS NULL OR "
    constraints: list[CheckConstraint] = [
        CheckConstraint(
            f"{null_guard}(latitude >= {MIN_LATITUDE} AND latitude <= {MAX_LATITUDE})",
            name="latitude_range",
        ),
        CheckConstraint(
            f"{'' if required else 'longitude IS NULL OR '}"
            f"(longitude >= {MIN_LONGITUDE} AND longitude <= {MAX_LONGITUDE})",
            name="longitude_range",
        ),
    ]
    if not required:
        constraints.append(
            CheckConstraint(
                "(latitude IS NULL) = (longitude IS NULL)",
                name="coordinates_paired",
            )
        )
    return tuple(constraints)


class CoordinatesMixin:
    """Adds an optional latitude/longitude pair to a model."""

    @declared_attr
    @classmethod
    def latitude(cls) -> Mapped[Decimal | None]:
        """Latitude in decimal degrees."""
        return mapped_column(
            COORDINATE_TYPE, nullable=True, default=None, doc="Latitude in decimal degrees."
        )

    @declared_attr
    @classmethod
    def longitude(cls) -> Mapped[Decimal | None]:
        """Longitude in decimal degrees."""
        return mapped_column(
            COORDINATE_TYPE, nullable=True, default=None, doc="Longitude in decimal degrees."
        )

    @property
    def has_coordinates(self) -> bool:
        """Whether both coordinates are populated."""
        return self.latitude is not None and self.longitude is not None


class RequiredCoordinatesMixin:
    """Adds a mandatory latitude/longitude pair to a model."""

    @declared_attr
    @classmethod
    def latitude(cls) -> Mapped[Decimal]:
        """Latitude in decimal degrees."""
        return mapped_column(COORDINATE_TYPE, nullable=False, doc="Latitude in decimal degrees.")

    @declared_attr
    @classmethod
    def longitude(cls) -> Mapped[Decimal]:
        """Longitude in decimal degrees."""
        return mapped_column(COORDINATE_TYPE, nullable=False, doc="Longitude in decimal degrees.")

    @property
    def has_coordinates(self) -> bool:
        """Always ``True``; coordinates are mandatory on this model."""
        return True


class CacheEntryMixin:
    """Adds the columns shared by every provider-backed cache table.

    ``cache_key`` is a deterministic digest of the normalised lookup arguments,
    which lets a cache row be found with a single unique-index probe instead of
    a multi-column comparison involving nullable coordinates.
    """

    @declared_attr
    @classmethod
    def cache_key(cls) -> Mapped[str]:
        """Deterministic digest identifying the cached lookup."""
        return mapped_column(
            String(CACHE_KEY_LENGTH),
            nullable=False,
            unique=True,
            index=True,
            doc="SHA-256 digest of the normalised lookup arguments.",
        )

    @declared_attr
    @classmethod
    def provider(cls) -> Mapped[str]:
        """Upstream provider that produced the cached payload."""
        return mapped_column(
            String(PROVIDER_MAX_LENGTH),
            nullable=False,
            index=True,
            doc="Upstream provider that produced the payload.",
        )

    @declared_attr
    @classmethod
    def expires_at(cls) -> Mapped[datetime]:
        """Expiry time of the cached payload."""
        return mapped_column(
            DateTime(timezone=True),
            nullable=False,
            index=True,
            doc="Expiry time of the cached payload, in UTC.",
        )

    @property
    def is_expired(self) -> bool:
        """Whether the cached payload is no longer valid."""
        return self.expires_at <= utc_now()

    def touch(self, expires_at: datetime) -> None:
        """Extend the lifetime of the cached payload.

        Args:
            expires_at: New expiry time in UTC.
        """
        self.expires_at = expires_at


def json_default() -> dict[str, Any]:
    """Return the default value for JSON columns (an empty object)."""
    return {}


class CacheRow(Base, CacheEntryMixin):
    """A row in a provider-backed cache table.

    Abstract, so it creates no table of its own. It exists so the generic cache
    repository can *promise* the two columns it queries on — ``cache_key`` and
    ``expires_at`` — instead of asserting them against a bound that only says
    "some model". A new cache table that forgets a column now fails to compile
    rather than at the first expiry sweep.
    """

    __abstract__ = True


__all__ = [
    "COORDINATE_TYPE",
    "CacheEntryMixin",
    "CacheRow",
    "CoordinatesMixin",
    "RequiredCoordinatesMixin",
    "coordinate_constraints",
    "enum_column",
    "json_default",
]
