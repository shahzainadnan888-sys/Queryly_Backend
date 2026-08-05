"""Tests for the geographic helpers and cache-key derivation."""

from __future__ import annotations

import pytest

from app.core.exceptions import ValidationFailedError
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.location_cache_repository import LocationCacheRepository
from app.utils.geo import bounding_box, haversine_km, normalize_coordinate

KARACHI = (24.8607, 67.0011)
LAHORE = (31.5204, 74.3587)


class TestBoundingBox:
    """The box always contains the circle it approximates."""

    def test_box_is_centred_on_the_point(self) -> None:
        box = bounding_box(*KARACHI, radius_km=10)

        assert box.min_latitude < KARACHI[0] < box.max_latitude
        assert box.min_longitude < KARACHI[1] < box.max_longitude

    def test_box_contains_every_point_within_the_radius(self) -> None:
        latitude, longitude = KARACHI
        box = bounding_box(latitude, longitude, radius_km=5)
        # A point due north, just inside the radius.
        northern = latitude + 5 / 111.32 * 0.9

        assert box.min_latitude <= northern <= box.max_latitude
        assert haversine_km(latitude, longitude, northern, longitude) < 5

    def test_longitude_span_widens_away_from_the_equator(self) -> None:
        equator = bounding_box(0.0, 0.0, radius_km=100)
        northern = bounding_box(60.0, 0.0, radius_km=100)

        equator_span = equator.max_longitude - equator.min_longitude
        northern_span = northern.max_longitude - northern.min_longitude

        assert northern_span > equator_span

    def test_box_is_clamped_to_valid_ranges(self) -> None:
        box = bounding_box(89.9, 179.9, radius_km=500)

        assert box.max_latitude <= 90.0
        assert box.max_longitude <= 180.0
        assert box.min_longitude >= -180.0

    @pytest.mark.parametrize(
        ("latitude", "longitude", "radius"),
        [(91.0, 0.0, 5), (0.0, 181.0, 5), (0.0, 0.0, -1)],
    )
    def test_invalid_input_is_rejected(
        self, latitude: float, longitude: float, radius: float
    ) -> None:
        with pytest.raises(ValidationFailedError):
            bounding_box(latitude, longitude, radius)


class TestHaversine:
    """Great-circle distances match known values."""

    def test_known_distance(self) -> None:
        distance = haversine_km(*KARACHI, *LAHORE)

        assert 1000 < distance < 1050

    def test_identical_points_are_zero_apart(self) -> None:
        assert haversine_km(*KARACHI, *KARACHI) == pytest.approx(0.0)

    def test_distance_is_symmetric(self) -> None:
        assert haversine_km(*KARACHI, *LAHORE) == pytest.approx(haversine_km(*LAHORE, *KARACHI))


class TestNormalizeCoordinate:
    """Coordinates are rounded to the stored precision."""

    def test_rounds_to_six_decimals(self) -> None:
        assert normalize_coordinate(24.86071234567) == 24.860712

    def test_none_passes_through(self) -> None:
        assert normalize_coordinate(None) is None


class TestCacheKeys:
    """Cache keys are deterministic and discriminating."""

    def test_key_is_stable_across_cosmetic_differences(self) -> None:
        first = BusinessSearchRepository.cache_key_for(
            "Plumbers", provider="overpass", latitude=24.8607, longitude=67.0011
        )
        second = BusinessSearchRepository.cache_key_for(
            "  plumbers  ", provider="Overpass", latitude=24.8607, longitude=67.0011
        )

        assert first == second

    def test_key_is_a_sha256_digest(self) -> None:
        key = BusinessSearchRepository.cache_key_for("plumbers", provider="overpass")

        assert len(key) == 64
        assert int(key, 16) >= 0

    def test_different_coordinates_produce_different_keys(self) -> None:
        near = BusinessSearchRepository.cache_key_for(
            "plumbers", provider="overpass", latitude=24.8607, longitude=67.0011
        )
        far = BusinessSearchRepository.cache_key_for(
            "plumbers", provider="overpass", latitude=31.5204, longitude=74.3587
        )

        assert near != far

    def test_missing_coordinates_differ_from_present_ones(self) -> None:
        without = BusinessSearchRepository.cache_key_for("plumbers", provider="overpass")
        with_coords = BusinessSearchRepository.cache_key_for(
            "plumbers", provider="overpass", latitude=0.0, longitude=0.0
        )

        assert without != with_coords

    def test_providers_do_not_share_a_namespace(self) -> None:
        assert LocationCacheRepository.cache_key_for(
            "Karachi", provider="nominatim"
        ) != LocationCacheRepository.cache_key_for("Karachi", provider="internal")

    def test_forward_and_reverse_lookups_use_distinct_keys(self) -> None:
        forward = LocationCacheRepository.cache_key_for("Karachi", provider="nominatim")
        reverse = LocationCacheRepository.reverse_cache_key_for(
            24.8607, 67.0011, provider="nominatim"
        )

        assert forward != reverse

    def test_address_whitespace_is_collapsed(self) -> None:
        assert LocationCacheRepository.cache_key_for(
            "Karachi,   Pakistan", provider="nominatim"
        ) == LocationCacheRepository.cache_key_for("Karachi, Pakistan", provider="nominatim")
