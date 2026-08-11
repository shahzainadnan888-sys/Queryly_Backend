"""Real-estate listing model.

The catalogue is seeded from the fixtures in :mod:`app.data.properties` rather
than fetched from an agency feed, but nothing here assumes that: the table, its
constraints and its indexes are the ones a live feed would need, so replacing
the seed with an importer is a change to one module.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import (
    FurnishingStatus,
    ListingType,
    PropertyStatus,
    PropertyType,
)
from app.core.constants import (
    ADDRESS_MAX_LENGTH,
    CITY_MAX_LENGTH,
    CURRENCY_CODE_LENGTH,
    DEFAULT_CURRENCY,
    MAX_BATHROOMS,
    MAX_BEDROOMS,
    MAX_PARKING_SPACES,
    MAX_PROPERTY_AREA_SQFT,
    MONEY_PRECISION,
    MONEY_SCALE,
    OWNER_NAME_MAX_LENGTH,
    PHONE_MAX_LENGTH,
    PROPERTY_AREA_MAX_LENGTH,
    PROPERTY_TITLE_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import (
    CoordinatesMixin,
    coordinate_constraints,
    enum_column,
    json_default,
)

if TYPE_CHECKING:
    from app.models.property_image import PropertyImage
    from app.models.visit import PropertyVisit


def _empty_list() -> list[Any]:
    """Return the default value for JSON array columns."""
    return []


class Property(Base, UUIDPrimaryKeyMixin, TimestampMixin, CoordinatesMixin):
    """A property offered for sale or for rent.

    ``bedrooms`` and ``bathrooms`` are nullable rather than zero-defaulted: an
    empty plot has no bedrooms, which is a different statement from "a house
    with zero bedrooms", and a search for two-bedroom homes must not rank plots
    as though they were studios.
    """

    __tablename__ = "properties"

    # ------------------------------------------------------------------
    # Description
    # ------------------------------------------------------------------
    title: Mapped[str] = mapped_column(
        String(PROPERTY_TITLE_MAX_LENGTH),
        nullable=False,
        doc="Headline shown in a listing.",
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default="",
        doc="Long-form description of the property.",
    )

    # ------------------------------------------------------------------
    # Location
    # ------------------------------------------------------------------
    city: Mapped[str] = mapped_column(
        String(CITY_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="City the property is in.",
    )
    area: Mapped[str] = mapped_column(
        String(PROPERTY_AREA_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Neighbourhood or sector within the city, e.g. `DHA Phase 5`.",
    )
    address: Mapped[str] = mapped_column(
        String(ADDRESS_MAX_LENGTH),
        nullable=False,
        default="",
        server_default="",
        doc="Street address of the property.",
    )
    nearby_landmarks: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=_empty_list,
        server_default="[]",
        doc="Notable places around the property, as a list of names.",
    )

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------
    property_type: Mapped[PropertyType] = mapped_column(
        enum_column(PropertyType, "property_type"),
        nullable=False,
        index=True,
        doc="Physical kind of the property.",
    )
    listing_type: Mapped[ListingType] = mapped_column(
        enum_column(ListingType, "listing_type"),
        nullable=False,
        index=True,
        doc="Whether the property is for sale or for rent.",
    )
    status: Mapped[PropertyStatus] = mapped_column(
        enum_column(PropertyStatus, "property_status"),
        nullable=False,
        default=PropertyStatus.AVAILABLE,
        server_default=PropertyStatus.AVAILABLE.value,
        index=True,
        doc="Whether the property can still be transacted on.",
    )

    # ------------------------------------------------------------------
    # Commercials
    # ------------------------------------------------------------------
    price: Mapped[Decimal] = mapped_column(
        Numeric(precision=MONEY_PRECISION, scale=MONEY_SCALE),
        nullable=False,
        doc="Sale price, or monthly rent for a rental listing.",
    )
    currency: Mapped[str] = mapped_column(
        String(CURRENCY_CODE_LENGTH),
        nullable=False,
        default=DEFAULT_CURRENCY,
        server_default=DEFAULT_CURRENCY,
        doc="ISO 4217 currency code the price is quoted in.",
    )

    # ------------------------------------------------------------------
    # Specification
    # ------------------------------------------------------------------
    bedrooms: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="Number of bedrooms; ``NULL`` where the concept does not apply.",
    )
    bathrooms: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="Number of bathrooms; ``NULL`` where the concept does not apply.",
    )
    area_sqft: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        doc="Covered area in square feet.",
    )
    parking_spaces: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Dedicated parking spaces included.",
    )
    furnished: Mapped[FurnishingStatus] = mapped_column(
        enum_column(FurnishingStatus, "furnishing_status"),
        nullable=False,
        default=FurnishingStatus.UNFURNISHED,
        server_default=FurnishingStatus.UNFURNISHED.value,
        doc="How much furniture the property comes with.",
    )
    amenities: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Utility and amenity flags: gas, electricity, internet, lift, security.",
    )

    # ------------------------------------------------------------------
    # Media and contact
    #
    # Imagery is **not** held here. It lives in ``property_images``, one row
    # per photograph, and ``thumbnail`` and ``gallery`` below are derived from
    # it. Two places recording the same thing is two places to disagree, and
    # the columns these replaced had drifted into holding a placeholder
    # service's URLs for listings that have no photograph at all.
    # ------------------------------------------------------------------
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
        doc=(
            "Account that manages the listing, and may therefore change its "
            "photographs. `NULL` for a catalogue listing nobody has claimed, "
            "which only an administrator can act on."
        ),
    )
    owner_name: Mapped[str | None] = mapped_column(
        String(OWNER_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Name of the owner or listing agent.",
    )
    owner_phone: Mapped[str | None] = mapped_column(
        String(PHONE_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Contact number for the owner or listing agent.",
    )

    visits: Mapped[list[PropertyVisit]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )
    # Eagerly loaded, unlike ``visits``: every representation of a listing
    # carries its imagery, so making callers ask for it would mean either an
    # N+1 or a lazy load raising in the middle of serialisation. ``selectin``
    # costs one extra statement per page rather than one per row.
    images: Mapped[list[PropertyImage]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by=(
            "[PropertyImage.is_primary.desc(), PropertyImage.sort_order, "
            "PropertyImage.created_at, PropertyImage.id]"
        ),
    )

    __table_args__ = (
        CheckConstraint("price >= 0", name="price_non_negative"),
        CheckConstraint("area_sqft > 0", name="area_positive"),
        CheckConstraint(f"area_sqft <= {MAX_PROPERTY_AREA_SQFT}", name="area_within_bounds"),
        CheckConstraint(
            f"bedrooms IS NULL OR (bedrooms >= 0 AND bedrooms <= {MAX_BEDROOMS})",
            name="bedrooms_range",
        ),
        CheckConstraint(
            f"bathrooms IS NULL OR (bathrooms >= 0 AND bathrooms <= {MAX_BATHROOMS})",
            name="bathrooms_range",
        ),
        CheckConstraint(
            f"parking_spaces >= 0 AND parking_spaces <= {MAX_PARKING_SPACES}",
            name="parking_spaces_range",
        ),
        CheckConstraint("char_length(currency) = 3", name="currency_code_length"),
        *coordinate_constraints(),
        # The catalogue is browsed by "where, to do what, for how much" far more
        # than by anything else, so that is the index the listing query rides.
        Index("ix_properties_city_listing_status", "city", "listing_type", "status"),
        Index("ix_properties_listing_price", "listing_type", "price"),
        Index("ix_properties_type_bedrooms", "property_type", "bedrooms"),
        Index("ix_properties_area_city", "area", "city"),
        Index("ix_properties_created_at", "created_at"),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def ordered_images(self) -> list[PropertyImage]:
        """Return the listing's photographs in their display order.

        Primary first, then the gallery by ``sort_order``, ties broken by age
        and finally by identifier. Sorted here as well as in the relationship's
        ``order_by`` because a collection mutated within the current
        transaction — an image just uploaded — has not been re-read from the
        database and would otherwise appear in insertion order.
        """
        return sorted(
            self.images,
            key=lambda image: (
                not image.is_primary,
                image.sort_order,
                image.created_at,
                str(image.id),
            ),
        )

    @property
    def thumbnail(self) -> str | None:
        """Return the URL of the lead photograph, or ``None`` when there is none.

        A listing with no photograph answers ``None`` rather than a stand-in:
        the client shows its own clearly-labelled artwork, which is honest,
        where a generated picture of *some* building would not be.
        """
        for image in self.images:
            if image.is_primary:
                return image.url
        return None

    @property
    def gallery(self) -> list[str]:
        """Return the URLs of the photographs other than the lead one."""
        return [image.url for image in self.ordered_images if not image.is_primary]

    @property
    def is_available(self) -> bool:
        """Whether the property can still be transacted on."""
        return self.status.is_available

    @property
    def is_rental(self) -> bool:
        """Whether the listing is a rental rather than a sale."""
        return self.listing_type is ListingType.RENT

    @property
    def price_per_sqft(self) -> Decimal | None:
        """Return the price per square foot, or ``None`` when area is unknown."""
        if not self.area_sqft:
            return None
        return self.price / Decimal(self.area_sqft)

    def has_amenity(self, name: str) -> bool:
        """Return whether a named amenity is present.

        Args:
            name: Amenity key, e.g. ``"gas"`` or ``"internet"``.

        Returns:
            ``True`` when the listing records that amenity as available.
        """
        return bool(self.amenities.get(name))

    def __repr__(self) -> str:
        """Return a debug representation including the location."""
        return f"<Property id={self.id!r} title={self.title!r} city={self.city!r}>"


__all__ = ["Property"]
