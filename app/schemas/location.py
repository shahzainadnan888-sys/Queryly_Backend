"""Request and response schemas for the maps, geocoding and places module."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.common.places import PlaceCategory
from app.core.constants import (
    NEARBY_MAX_RADIUS_METERS_DEFAULT,
    OSM_ELEMENT_URL,
    OSM_LINK_ZOOM,
)
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import Latitude, Longitude


class PlaceSortOrder(StrEnum):
    """How a list of nearby places is ordered."""

    RELEVANCE = "relevance"
    DISTANCE = "distance"
    RATING = "rating"
    NAME = "name"


class Coordinates(BaseSchema):
    """A point on Earth."""

    latitude: Latitude
    longitude: Longitude


class LocationResponse(BaseSchema):
    """A resolved place on the map.

    The same shape answers forward geocoding, reverse geocoding and free-text
    place search, so a client parses one thing.
    """

    display_name: str = Field(description="Full human-readable name of the place.")
    latitude: float = Field(description="Latitude in decimal degrees.")
    longitude: float = Field(description="Longitude in decimal degrees.")
    address: str | None = Field(default=None, description="Street address, when known.")
    city: str | None = Field(default=None, description="City, town or village.")
    state: str | None = Field(default=None, description="State, province or region.")
    country: str | None = Field(default=None, description="Country name.")
    country_code: str | None = Field(default=None, description="ISO 3166-1 alpha-2 country code.")
    postal_code: str | None = Field(default=None, description="Postal or ZIP code.")
    place_type: str | None = Field(
        default=None, description="What kind of feature this is, e.g. `city` or `house`."
    )
    osm_url: str | None = Field(default=None, description="Link to the place on OpenStreetMap.")
    provider: str = Field(default="nominatim", description="Service that resolved it.")
    cached: bool = Field(default=False, description="Whether it came from the cache.")


class GeocodeRequest(BaseSchema):
    """An address to resolve into coordinates."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"address": "Empress Market, Karachi", "limit": 1}}
    }

    address: str = Field(
        min_length=2, max_length=500, description="Address or place name to resolve."
    )
    country_code: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z]{2}$",
        description="ISO 3166-1 alpha-2 code to bias the search towards.",
    )
    limit: int = Field(default=1, ge=1, le=10, description="Maximum candidates to return.")


class ReverseGeocodeRequest(Coordinates):
    """Coordinates to resolve into an address."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"latitude": 24.8607, "longitude": 67.0011}}
    }


class PlaceSearchRequest(BaseSchema):
    """A free-text place search, optionally biased around a point."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {"query": "Karachi airport", "latitude": 24.8607, "longitude": 67.0011}
        }
    }

    query: str = Field(min_length=2, max_length=500, description="What to look for.")
    latitude: Latitude | None = Field(default=None, description="Bias results near this point.")
    longitude: Longitude | None = Field(default=None, description="Bias results near this point.")
    country_code: str | None = Field(
        default=None, pattern=r"^[A-Za-z]{2}$", description="Restrict to a country."
    )
    limit: int = Field(default=5, ge=1, le=20, description="Maximum results to return.")

    @model_validator(mode="after")
    def _validate_pair(self) -> Self:
        """Reject a half-specified coordinate pair."""
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self


class NearbySearchRequest(BaseSchema):
    """A search for places around a point.

    Supply coordinates directly, or an `address` to geocode first. When neither
    is given the signed-in user's last known location is used, and if there is
    none the response asks for one.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "examples": [
                {
                    "category": "plumber",
                    "latitude": 24.8607,
                    "longitude": 67.0011,
                    "radius_meters": 3000,
                },
                {"category": "restaurant", "address": "Karachi", "open_now": True},
            ]
        }
    }

    category: PlaceCategory | None = Field(default=None, description="Kind of place to look for.")
    keyword: str | None = Field(
        default=None,
        max_length=200,
        description="Free text to match against names, and to infer a category from.",
    )
    latitude: Latitude | None = Field(default=None, description="Centre of the search.")
    longitude: Longitude | None = Field(default=None, description="Centre of the search.")
    address: str | None = Field(
        default=None, max_length=500, description="Address to geocode and search around."
    )
    radius_meters: int = Field(
        default=3_000,
        ge=50,
        le=NEARBY_MAX_RADIUS_METERS_DEFAULT,
        description="How far from the centre to search.",
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum places to return.")
    open_now: bool = Field(
        default=False, description="Keep only places whose opening hours say they are open."
    )
    sort_by: PlaceSortOrder = Field(
        default=PlaceSortOrder.RELEVANCE, description="How to order the results."
    )
    save_location: bool = Field(
        default=True,
        description="Remember these coordinates as the user's location for later requests.",
    )

    @model_validator(mode="after")
    def _validate_inputs(self) -> Self:
        """Reject a half-specified coordinate pair or an empty search."""
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        if self.category is None and not (self.keyword and self.keyword.strip()):
            raise ValueError("either a category or a keyword is required")
        return self


class OpeningHours(BaseSchema):
    """What a place's opening hours say."""

    raw: str = Field(description="The `opening_hours` value exactly as tagged.")
    open_now: bool | None = Field(
        default=None, description="Whether it is open now, when that could be determined."
    )


class BusinessResult(BaseSchema):
    """One place found near the search centre."""

    name: str = Field(description="Name of the place.")
    category: PlaceCategory = Field(description="Category it was matched under.")
    osm_type: str = Field(description="OpenStreetMap element type: node, way or relation.")
    osm_id: int = Field(description="OpenStreetMap element identifier.")
    latitude: float = Field(description="Latitude in decimal degrees.")
    longitude: float = Field(description="Longitude in decimal degrees.")
    address: str | None = Field(default=None, description="Street address, when tagged.")
    city: str | None = Field(default=None, description="City, when tagged.")
    distance_meters: float = Field(ge=0, description="Distance from the search centre.")
    osm_url: str = Field(description="Link to the place on OpenStreetMap.")
    phone: str | None = Field(default=None, description="Telephone number, when tagged.")
    website: str | None = Field(default=None, description="Website, when tagged.")
    opening_hours: OpeningHours | None = Field(
        default=None, description="Opening hours, when tagged."
    )
    rating: float | None = Field(
        default=None, ge=0, le=5, description="Rating, when the data carries one."
    )
    completeness: float = Field(
        default=0.0, ge=0, le=1, description="How much useful detail the entry carries."
    )
    popularity: float = Field(
        default=0.0, ge=0, le=1, description="Signal of how well known the place is."
    )
    rank_score: float = Field(
        default=0.0, ge=0, le=1, description="Blended score the ordering is based on."
    )
    tags: dict[str, str] = Field(default_factory=dict, description="Remaining OpenStreetMap tags.")


class NearbyResponse(BaseSchema):
    """The places found around a point."""

    category: PlaceCategory | None = Field(default=None, description="Category searched for.")
    center: Coordinates = Field(description="Point the search was centred on.")
    radius_meters: int = Field(description="Radius that was searched.")
    location: LocationResponse | None = Field(
        default=None, description="What the centre resolves to, when known."
    )
    results: list[BusinessResult] = Field(
        default_factory=list, description="Places found, best first."
    )
    total: int = Field(ge=0, description="How many places were returned.")
    provider: str = Field(default="overpass", description="Service that supplied the places.")
    cached: bool = Field(default=False, description="Whether the results came from the cache.")
    duration_ms: float = Field(ge=0, description="How long the search took.")


class LocationRequiredResponse(BaseSchema):
    """Asks the caller for a location before a nearby search can run."""

    location_required: Literal[True] = True
    category: PlaceCategory | None = Field(
        default=None, description="Category the assistant intends to search for."
    )
    message: str = Field(description="Human-readable prompt to show the user.")
    accepted_inputs: list[str] = Field(
        default_factory=lambda: ["coordinates", "address"],
        description="Ways the caller may supply a location.",
    )


class LocationHistoryResponse(EntitySchema):
    """One recorded location search."""

    user_id: UUID = Field(description="User who issued the search.")
    conversation_id: UUID | None = Field(
        default=None, description="Conversation the search belonged to."
    )
    query: str = Field(description="What was searched for.")
    search_type: str = Field(description="Category the search was classified into.")
    latitude: float | None = Field(default=None, description="Latitude of the search centre.")
    longitude: float | None = Field(default=None, description="Longitude of the search centre.")
    radius_meters: int | None = Field(default=None, description="Radius that was searched.")
    provider: str | None = Field(default=None, description="Provider that answered.")
    result_count: int = Field(ge=0, description="Number of places returned.")
    duration_ms: int = Field(ge=0, description="How long the search took.")
    cached: bool = Field(description="Whether the results came from the cache.")


class LocationHistoryStats(BaseSchema):
    """Aggregate location activity for the signed-in account."""

    total: int = Field(ge=0, description="Total number of recorded location searches.")
    cached: int = Field(ge=0, description="How many were served from the cache.")
    by_category: dict[str, int] = Field(
        default_factory=dict, description="Search count per category."
    )
    top_queries: list[str] = Field(
        default_factory=list, description="Most frequently issued searches."
    )


class LocationDeletionResult(BaseSchema):
    """How many history entries a delete removed."""

    deleted: int = Field(ge=0, description="Number of entries deleted.")


class PlaceIntent(BaseSchema):
    """Whether a message is asking for somewhere to go."""

    needs_places: bool = Field(description="Whether the message wants a nearby place.")
    category: PlaceCategory | None = Field(
        default=None, description="Category the message points at."
    )
    keyword: str | None = Field(default=None, description="Free text to match names against.")
    radius_meters: int | None = Field(default=None, description="Radius the message implies.")
    reason: str = Field(description="Short explanation of the decision.")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Classifier confidence.")
    decided_by: Literal["rule", "model", "override"] = Field(
        description="Whether a rule, the classifier, or the caller decided."
    )


class UserLocation(BaseSchema):
    """The location the backend currently associates with a user."""

    latitude: float | None = Field(default=None, description="Latitude in decimal degrees.")
    longitude: float | None = Field(default=None, description="Longitude in decimal degrees.")
    updated_at: datetime | None = Field(
        default=None, description="When the location was last recorded, in UTC."
    )
    city: str | None = Field(default=None, description="City from the user's profile.")
    country: str | None = Field(default=None, description="Country from the user's profile.")

    @property
    def is_known(self) -> bool:
        """Whether usable coordinates are on file."""
        return self.latitude is not None and self.longitude is not None

    def to_point(self) -> Coordinates | None:
        """Return the stored coordinates, or ``None`` when there are none."""
        if self.latitude is None or self.longitude is None:
            return None
        return Coordinates(latitude=self.latitude, longitude=self.longitude)


class PlacesEvent(BaseSchema):
    """Streaming event announcing the places an answer will use."""

    event: Literal["places"] = "places"
    category: PlaceCategory | None = Field(default=None, description="Category searched for.")
    center: Coordinates | None = Field(default=None, description="Point searched around.")
    results: list[BusinessResult] = Field(
        default_factory=list, description="Places found, best first."
    )
    provider: str | None = Field(default=None, description="Provider that supplied them.")
    cached: bool = Field(default=False, description="Whether they came from the cache.")
    duration_ms: float = Field(default=0.0, ge=0, description="Time spent searching.")


class LocationRequiredEvent(BaseSchema):
    """Streaming event asking the client for a location."""

    event: Literal["location_required"] = "location_required"
    category: PlaceCategory | None = Field(
        default=None, description="Category the assistant intends to search for."
    )
    message: str = Field(description="Human-readable prompt to show the user.")


def osm_url_for(osm_type: str, osm_id: int) -> str:
    """Return the OpenStreetMap page for an element.

    Args:
        osm_type: Element type: ``node``, ``way`` or ``relation``.
        osm_id: Element identifier.

    Returns:
        A browsable OpenStreetMap URL.
    """
    return f"{OSM_ELEMENT_URL}/{osm_type}/{osm_id}"


def osm_url_for_point(latitude: float, longitude: float) -> str:
    """Return an OpenStreetMap link centred on a coordinate.

    Args:
        latitude: Latitude in decimal degrees.
        longitude: Longitude in decimal degrees.

    Returns:
        A browsable OpenStreetMap URL.
    """
    from app.core.constants import OSM_ELEMENT_URL

    return (
        f"{OSM_ELEMENT_URL}/?mlat={latitude}&mlon={longitude}"
        f"#map={OSM_LINK_ZOOM}/{latitude}/{longitude}"
    )


def tags_to_dict(tags: Any) -> dict[str, str]:
    """Return OpenStreetMap tags as a plain string mapping.

    Args:
        tags: Raw ``tags`` object from the provider.

    Returns:
        The tags, with non-string values coerced and missing input yielding an
        empty mapping.
    """
    if not isinstance(tags, dict):
        return {}
    return {str(key): str(value) for key, value in tags.items()}


__all__ = [
    "BusinessResult",
    "Coordinates",
    "GeocodeRequest",
    "LocationDeletionResult",
    "LocationHistoryResponse",
    "LocationHistoryStats",
    "LocationRequiredEvent",
    "LocationRequiredResponse",
    "LocationResponse",
    "NearbyResponse",
    "NearbySearchRequest",
    "OpeningHours",
    "PlaceIntent",
    "PlaceSearchRequest",
    "PlaceSortOrder",
    "PlacesEvent",
    "ReverseGeocodeRequest",
    "UserLocation",
    "osm_url_for",
    "osm_url_for_point",
    "tags_to_dict",
]
