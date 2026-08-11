"""Request and response schemas for the property catalogue and viewings."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Self
from uuid import UUID

from pydantic import AliasChoices, Field, model_validator

from app.common.enums import (
    FurnishingStatus,
    ListingType,
    PropertyStatus,
    PropertyType,
    VisitStatus,
)
from app.core.constants import (
    DEFAULT_CURRENCY,
    DEFAULT_RECOMMENDATION_LIMIT,
    MAX_BATHROOMS,
    MAX_BEDROOMS,
    MAX_RECOMMENDATION_LIMIT,
    PROPERTY_IMAGE_ALT_MAX_LENGTH,
    SUPPORT_TEXT_MAX_LENGTH,
)
from app.schemas.common import BaseSchema, EntitySchema


class PropertyImageResponse(EntitySchema):
    """One photograph attached to a listing."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed",
                "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
                "url": (
                    "/media/properties/6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8/primary/9c3d8b7a.jpg"
                ),
                "is_primary": True,
                "sort_order": 0,
                "content_type": "image/jpeg",
                "size_bytes": 284_913,
            }
        }
    }

    property_id: UUID = Field(description="Listing the photograph belongs to.")
    url: str = Field(description="Where the photograph is served from.")
    storage_key: str = Field(
        description=(
            "Backend-agnostic key the file is stored under. Persist this "
            "rather than `url`: a change of storage backend invalidates a URL "
            "but not a key."
        )
    )
    is_primary: bool = Field(description="Whether this is the listing's lead image.")
    sort_order: int = Field(description="Position within the gallery; lower sorts first.")
    content_type: str = Field(description="Format identified from the file's bytes.")
    size_bytes: int = Field(description="Size of the stored file.")
    original_filename: str | None = Field(
        default=None, description="Name the uploaded file had, kept for display."
    )
    alt_text: str | None = Field(
        default=None, description="Short description of what the photograph shows."
    )


class PropertyImageUpdate(BaseSchema):
    """Changes accepted against an existing photograph."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"is_primary": True}}
    }

    is_primary: bool | None = Field(
        default=None,
        description=(
            "Promote this photograph to the lead image, demoting whichever "
            "held the slot. The file is relocated to match."
        ),
    )
    sort_order: int | None = Field(
        default=None, ge=0, description="New position within the gallery."
    )
    alt_text: str | None = Field(
        default=None,
        max_length=PROPERTY_IMAGE_ALT_MAX_LENGTH,
        description="Replacement description of what the photograph shows.",
    )

    @model_validator(mode="after")
    def _require_a_change(self) -> Self:
        """Reject a request that asks for nothing."""
        if self.is_primary is None and self.sort_order is None and self.alt_text is None:
            raise ValueError("supply at least one of is_primary, sort_order or alt_text")
        return self


class PropertySummary(BaseSchema):
    """A listing as it appears in a result list."""

    id: UUID = Field(description="Primary identifier of the listing.")
    title: str = Field(description="Headline of the listing.")
    city: str = Field(description="City the property is in.")
    area: str = Field(description="Neighbourhood within the city.")
    property_type: PropertyType = Field(description="Physical kind of the property.")
    listing_type: ListingType = Field(description="Whether it is for sale or for rent.")
    status: PropertyStatus = Field(description="Availability of the property.")
    price: Decimal = Field(description="Sale price, or monthly rent for a rental.")
    currency: str = Field(default=DEFAULT_CURRENCY, description="ISO 4217 currency code.")
    bedrooms: int | None = Field(default=None, description="Bedrooms, where applicable.")
    bathrooms: int | None = Field(default=None, description="Bathrooms, where applicable.")
    area_sqft: int = Field(description="Covered area in square feet.")
    thumbnail: str | None = Field(default=None, description="URL of the lead image.")


class PropertyResponse(EntitySchema):
    """A listing in full."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "id": "6f1a...",
                "title": "3 Bedroom Apartment in F-11",
                "city": "Islamabad",
                "area": "F-11",
                "property_type": "apartment",
                "listing_type": "sale",
                "status": "available",
                "price": "42500000.00",
                "currency": "PKR",
                "bedrooms": 3,
                "bathrooms": 2,
                "area_sqft": 1850,
            }
        }
    }

    title: str = Field(description="Headline of the listing.")
    description: str = Field(description="Long-form description.")
    city: str = Field(description="City the property is in.")
    area: str = Field(description="Neighbourhood within the city.")
    address: str = Field(description="Street address.")
    property_type: PropertyType = Field(description="Physical kind of the property.")
    listing_type: ListingType = Field(description="Whether it is for sale or for rent.")
    status: PropertyStatus = Field(description="Availability of the property.")
    price: Decimal = Field(description="Sale price, or monthly rent for a rental.")
    currency: str = Field(description="ISO 4217 currency code.")
    bedrooms: int | None = Field(default=None, description="Bedrooms, where applicable.")
    bathrooms: int | None = Field(default=None, description="Bathrooms, where applicable.")
    area_sqft: int = Field(description="Covered area in square feet.")
    parking_spaces: int = Field(description="Dedicated parking spaces.")
    furnished: FurnishingStatus = Field(description="How much furniture is included.")
    amenities: dict[str, Any] = Field(
        default_factory=dict, description="Utility and amenity flags."
    )
    latitude: Decimal | None = Field(default=None, description="Latitude in decimal degrees.")
    longitude: Decimal | None = Field(default=None, description="Longitude in decimal degrees.")
    thumbnail: str | None = Field(
        default=None,
        description=(
            "URL of the lead photograph, or `null` when the listing has none "
            "yet. Derived from the property's images — the one marked primary."
        ),
    )
    gallery: list[str] = Field(
        default_factory=list,
        description=(
            "URLs of the remaining photographs, in gallery order. Empty until images are uploaded."
        ),
    )
    images: list[PropertyImageResponse] = Field(
        default_factory=list,
        # Read from the model's ordered view so a listing serialised in the
        # same transaction as an upload still comes back in display order.
        validation_alias=AliasChoices("ordered_images", "images"),
        description=(
            "The same photographs in full, carrying the identifiers needed to "
            "reorder or delete one. `thumbnail` and `gallery` are the URL-only "
            "view of this list."
        ),
    )
    nearby_landmarks: list[str] = Field(
        default_factory=list, description="Notable places around the property."
    )
    owner_name: str | None = Field(default=None, description="Owner or listing agent.")
    owner_phone: str | None = Field(default=None, description="Contact number.")


class PropertyFilters(BaseSchema):
    """The criteria a catalogue search may be narrowed by."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "city": "Lahore",
                "listing_type": "sale",
                "property_types": ["apartment", "house"],
                "max_price": "25000000",
                "min_bedrooms": 3,
            }
        }
    }

    query: str | None = Field(default=None, max_length=200, description="Free-text term.")
    city: str | None = Field(default=None, max_length=100, description="City to search in.")
    area: str | None = Field(
        default=None, max_length=120, description="Neighbourhood, matched as a prefix."
    )
    property_types: list[PropertyType] | None = Field(
        default=None, description="Restrict to these physical kinds."
    )
    listing_type: ListingType | None = Field(
        default=None, description="Restrict to sale or rent listings."
    )
    status: PropertyStatus | None = Field(
        default=PropertyStatus.AVAILABLE,
        description="Availability to filter on. Send `null` to include every state.",
    )
    min_price: Decimal | None = Field(default=None, ge=0, description="Lowest acceptable price.")
    max_price: Decimal | None = Field(default=None, ge=0, description="Highest acceptable price.")
    min_bedrooms: int | None = Field(
        default=None, ge=0, le=MAX_BEDROOMS, description="Fewest acceptable bedrooms."
    )
    max_bedrooms: int | None = Field(
        default=None, ge=0, le=MAX_BEDROOMS, description="Most acceptable bedrooms."
    )
    min_bathrooms: int | None = Field(
        default=None, ge=0, le=MAX_BATHROOMS, description="Fewest acceptable bathrooms."
    )
    min_area_sqft: int | None = Field(default=None, ge=0, description="Smallest covered area.")
    max_area_sqft: int | None = Field(default=None, ge=0, description="Largest covered area.")

    @model_validator(mode="after")
    def _validate_ranges(self) -> Self:
        """Reject a range whose bounds are the wrong way round.

        Caught here rather than left to the query: an inverted range silently
        returns nothing, which reads as "no such property" instead of "your
        filter is contradictory".
        """
        pairs = (
            ("price", self.min_price, self.max_price),
            ("bedrooms", self.min_bedrooms, self.max_bedrooms),
            ("area_sqft", self.min_area_sqft, self.max_area_sqft),
        )
        for name, low, high in pairs:
            if low is not None and high is not None and low > high:
                raise ValueError(f"min_{name} cannot exceed max_{name}")
        return self


class RecommendationRequest(BaseSchema):
    """What a customer is looking for, in their own terms."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "budget": "15000000",
                "city": "Islamabad",
                "areas": ["DHA Phase 2"],
                "bedrooms": 3,
                "listing_type": "sale",
                "limit": 5,
            }
        }
    }

    message: str | None = Field(
        default=None,
        max_length=1000,
        description=(
            "What the customer said, in their own words. Preferences are read "
            "out of it and merged with any given explicitly below."
        ),
    )
    city: str | None = Field(default=None, max_length=100, description="Preferred city.")
    areas: list[str] | None = Field(default=None, description="Preferred neighbourhoods.")
    budget: Decimal | None = Field(default=None, gt=0, description="What they can spend.")
    listing_type: ListingType | None = Field(
        default=None, description="Whether they are buying or renting."
    )
    property_types: list[PropertyType] | None = Field(
        default=None, description="Kinds they are interested in."
    )
    bedrooms: int | None = Field(
        default=None, ge=0, le=MAX_BEDROOMS, description="Bedrooms wanted."
    )
    bathrooms: int | None = Field(
        default=None, ge=0, le=MAX_BATHROOMS, description="Bathrooms wanted."
    )
    limit: int = Field(
        default=DEFAULT_RECOMMENDATION_LIMIT,
        ge=1,
        le=MAX_RECOMMENDATION_LIMIT,
        description="Largest number of recommendations to return.",
    )

    @model_validator(mode="after")
    def _require_something(self) -> Self:
        """Reject a request that expresses no preference at all."""
        stated = any(
            (
                self.message,
                self.city,
                self.areas,
                self.budget,
                self.listing_type,
                self.property_types,
                self.bedrooms is not None,
                self.bathrooms is not None,
            )
        )
        if not stated:
            raise ValueError("describe what you are looking for, or set at least one preference")
        return self


class PropertyRecommendation(BaseSchema):
    """A recommended listing, with why it was chosen."""

    property: PropertySummary = Field(description="The recommended listing.")
    score: float = Field(ge=0.0, le=1.0, description="How well it matches, from 0 to 1.")
    reasons: list[str] = Field(
        default_factory=list, description="Why it scored well, in plain language."
    )


class PropertyFacets(BaseSchema):
    """The values the catalogue can be filtered by."""

    cities: list[str] = Field(description="Cities holding available listings.")
    areas: list[str] = Field(description="Neighbourhoods holding available listings.")
    property_types: list[str] = Field(description="Physical kinds available.")
    listing_types: list[str] = Field(description="Sale and rent.")
    min_price: Decimal | None = Field(default=None, description="Cheapest available listing.")
    max_price: Decimal | None = Field(default=None, description="Dearest available listing.")
    counts_by_city: dict[str, int] = Field(
        default_factory=dict, description="Available listings per city."
    )


# ----------------------------------------------------------------------
# Visits
# ----------------------------------------------------------------------
class VisitCreate(BaseSchema):
    """Payload accepted when booking a viewing."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "property_id": "6f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8",
                "visit_date": "2026-08-20",
                "visit_time": "15:30",
                "notes": "Please call when you arrive.",
            }
        }
    }

    property_id: UUID = Field(description="Property to view.")
    visit_date: date = Field(description="Local date of the viewing.")
    visit_time: time = Field(description="Local start time, e.g. `15:30`.")
    notes: str | None = Field(
        default=None, max_length=SUPPORT_TEXT_MAX_LENGTH, description="Anything to pass on."
    )


class VisitUpdate(BaseSchema):
    """Payload accepted when moving a viewing."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"visit_date": "2026-08-22", "visit_time": "11:00"}}
    }

    visit_date: date = Field(description="New local date.")
    visit_time: time = Field(description="New local start time.")
    notes: str | None = Field(
        default=None, max_length=SUPPORT_TEXT_MAX_LENGTH, description="Replacement notes."
    )


class VisitCancel(BaseSchema):
    """Payload accepted when cancelling a viewing."""

    reason: str | None = Field(
        default=None, max_length=SUPPORT_TEXT_MAX_LENGTH, description="Why it is cancelled."
    )


class VisitResponse(EntitySchema):
    """A booked viewing."""

    property_id: UUID = Field(description="Property being viewed.")
    property: PropertySummary | None = Field(
        default=None, description="The listing, when it was loaded alongside."
    )
    visit_date: date = Field(description="Local date of the viewing.")
    visit_time: time = Field(description="Local start time.")
    status: VisitStatus = Field(description="Where the viewing is in its lifecycle.")
    notes: str | None = Field(default=None, description="Anything passed on to the agent.")
    cancellation_reason: str | None = Field(default=None, description="Why it was cancelled.")
    cancelled_at: datetime | None = Field(default=None, description="When it was cancelled, UTC.")


__all__ = [
    "PropertyFacets",
    "PropertyFilters",
    "PropertyImageResponse",
    "PropertyImageUpdate",
    "PropertyRecommendation",
    "PropertyResponse",
    "PropertySummary",
    "RecommendationRequest",
    "VisitCancel",
    "VisitCreate",
    "VisitResponse",
    "VisitUpdate",
]
