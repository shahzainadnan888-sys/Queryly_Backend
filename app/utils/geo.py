"""Geographic helpers used by location-aware queries."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

from app.core.constants import (
    COORDINATE_PRECISION,
    MAX_LATITUDE,
    MAX_LONGITUDE,
    MIN_LATITUDE,
    MIN_LONGITUDE,
)
from app.utils.validators import ensure_in_range

#: Mean radius of the Earth in kilometres.
EARTH_RADIUS_KM: Final[float] = 6371.0088


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """An axis-aligned latitude/longitude window.

    Attributes:
        min_latitude: Southern edge in decimal degrees.
        max_latitude: Northern edge in decimal degrees.
        min_longitude: Western edge in decimal degrees.
        max_longitude: Eastern edge in decimal degrees.
    """

    min_latitude: float
    max_latitude: float
    min_longitude: float
    max_longitude: float


def bounding_box(latitude: float, longitude: float, radius_km: float) -> BoundingBox:
    """Return the smallest box containing a circle of ``radius_km``.

    The box is an index-friendly pre-filter for radius queries: it never
    excludes a point inside the circle, but may include points just outside it,
    so callers needing exact results should rank by distance afterwards.

    Args:
        latitude: Centre latitude in decimal degrees.
        longitude: Centre longitude in decimal degrees.
        radius_km: Radius in kilometres.

    Returns:
        The bounding box, clamped to valid coordinate ranges.

    Raises:
        ValidationFailedError: If the centre or the radius is out of range.
    """
    ensure_in_range(latitude, minimum=MIN_LATITUDE, maximum=MAX_LATITUDE, field="latitude")
    ensure_in_range(longitude, minimum=MIN_LONGITUDE, maximum=MAX_LONGITUDE, field="longitude")
    ensure_in_range(radius_km, minimum=0.0, maximum=20_000.0, field="radius_km")

    latitude_delta = math.degrees(radius_km / EARTH_RADIUS_KM)
    # Meridians converge towards the poles, so a kilometre spans more degrees
    # of longitude the further from the equator the centre lies.
    cosine = math.cos(math.radians(latitude))
    longitude_delta = 180.0 if abs(cosine) < 1e-9 else latitude_delta / abs(cosine)

    return BoundingBox(
        min_latitude=max(MIN_LATITUDE, latitude - latitude_delta),
        max_latitude=min(MAX_LATITUDE, latitude + latitude_delta),
        min_longitude=max(MIN_LONGITUDE, longitude - longitude_delta),
        max_longitude=min(MAX_LONGITUDE, longitude + longitude_delta),
    )


def haversine_km(
    latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float
) -> float:
    """Return the great-circle distance between two points in kilometres.

    Args:
        latitude_a: Latitude of the first point.
        longitude_a: Longitude of the first point.
        latitude_b: Latitude of the second point.
        longitude_b: Longitude of the second point.

    Returns:
        The distance in kilometres.
    """
    lat_a, lon_a, lat_b, lon_b = map(
        math.radians, (latitude_a, longitude_a, latitude_b, longitude_b)
    )
    delta_lat = lat_b - lat_a
    delta_lon = lon_b - lon_a
    inner = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(inner))


def normalize_coordinate(value: float | None) -> float | None:
    """Round a coordinate to the precision stored in the database.

    Rounding before hashing keeps cache keys stable across callers that send
    slightly different float representations of the same place.

    Args:
        value: Coordinate in decimal degrees, or ``None``.

    Returns:
        The rounded coordinate, or ``None``.
    """
    return None if value is None else round(float(value), COORDINATE_PRECISION)


__all__ = [
    "EARTH_RADIUS_KM",
    "BoundingBox",
    "bounding_box",
    "haversine_km",
    "normalize_coordinate",
]
