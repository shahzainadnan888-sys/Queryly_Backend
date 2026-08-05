"""Shared pydantic base classes and mixins."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.utils.datetime_utils import utc_now


class BaseSchema(BaseModel):
    """Base class for every schema exchanged over the API."""

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
        str_strip_whitespace=True,
        validate_assignment=True,
        extra="ignore",
        ser_json_timedelta="float",
    )


class TimestampMixin(BaseModel):
    """Adds standard audit timestamps to a schema."""

    created_at: datetime = Field(description="Creation time in UTC.")
    updated_at: datetime = Field(description="Last modification time in UTC.")


class IdentifiedMixin(BaseModel):
    """Adds a primary identifier to a schema."""

    id: Any = Field(description="Primary identifier of the resource.")


class CoordinatesSchema(BaseSchema):
    """Optional latitude/longitude pair validated as a unit.

    Mirrors the database constraint: a location is either fully specified or
    fully absent, never half of a coordinate pair.
    """

    latitude: float | None = Field(
        default=None, ge=-90.0, le=90.0, description="Latitude in decimal degrees."
    )
    longitude: float | None = Field(
        default=None, ge=-180.0, le=180.0, description="Longitude in decimal degrees."
    )

    @model_validator(mode="after")
    def _validate_pair(self) -> Self:
        """Reject a half-specified coordinate pair."""
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self

    @property
    def has_coordinates(self) -> bool:
        """Whether both coordinates are populated."""
        return self.latitude is not None and self.longitude is not None


class EntitySchema(BaseSchema):
    """Base response schema for a persisted row.

    Carries the identifier and audit columns every table shares, so concrete
    response schemas only declare their own fields.
    """

    id: UUID = Field(description="Primary identifier of the resource.")
    created_at: datetime = Field(description="Creation time in UTC.")
    updated_at: datetime = Field(description="Last modification time in UTC.")


class Message(BaseSchema):
    """Simple message payload used by endpoints without a resource body."""

    detail: str = Field(description="Human-readable detail message.")
    timestamp: datetime = Field(default_factory=utc_now, description="Emission time in UTC.")


__all__ = [
    "BaseSchema",
    "CoordinatesSchema",
    "EntitySchema",
    "IdentifiedMixin",
    "Message",
    "TimestampMixin",
]
