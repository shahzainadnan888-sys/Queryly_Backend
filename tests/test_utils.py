"""Unit tests for the utility layer."""

from __future__ import annotations

import time

import pytest

from app.core.exceptions import ValidationFailedError
from app.utils.datetime_utils import ensure_utc, humanize_duration, is_expired, utc_now
from app.utils.ids import is_valid_uuid, new_uuid7, prefixed_id, short_id
from app.utils.pagination import (
    calculate_offset,
    calculate_total_pages,
    normalize_page_size,
    paginate_sequence,
)
from app.utils.strings import mask_email, sanitize, slugify, to_snake_case, truncate
from app.utils.validators import ensure_not_blank, is_valid_coordinates, is_valid_email


class TestDatetimeUtils:
    """Timezone and duration helpers."""

    def test_utc_now_is_timezone_aware(self) -> None:
        assert utc_now().tzinfo is not None

    def test_ensure_utc_promotes_naive_datetimes(self) -> None:
        naive = utc_now().replace(tzinfo=None)
        assert ensure_utc(naive).tzinfo is not None

    def test_past_timestamps_are_expired(self) -> None:
        assert is_expired(utc_now().replace(year=2000))

    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [(0.25, "250ms"), (5, "5s"), (65, "1m 5s"), (3665, "1h 1m 5s")],
    )
    def test_humanize_duration(self, seconds: float, expected: str) -> None:
        assert humanize_duration(seconds) == expected


class TestIds:
    """Identifier generation."""

    def test_uuid7_is_a_valid_version_7_uuid(self) -> None:
        generated = new_uuid7()
        assert generated.version == 7
        assert is_valid_uuid(str(generated))

    def test_uuid7_values_are_time_ordered(self) -> None:
        """Values generated in different milliseconds sort chronologically."""
        first = new_uuid7()
        time.sleep(0.002)
        second = new_uuid7()

        assert first < second

    def test_short_id_length(self) -> None:
        assert len(short_id(8)) == 8

    def test_short_id_rejects_non_positive_length(self) -> None:
        with pytest.raises(ValueError, match="positive integer"):
            short_id(0)

    def test_prefixed_id_format(self) -> None:
        assert prefixed_id("usr", 6).startswith("usr_")


class TestStrings:
    """String normalisation helpers."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("Nearby Plumbers!", "nearby-plumbers"), ("  Café  Münich ", "cafe-munich")],
    )
    def test_slugify(self, value: str, expected: str) -> None:
        assert slugify(value) == expected

    def test_to_snake_case(self) -> None:
        assert to_snake_case("BusinessSearchProvider") == "business_search_provider"

    def test_truncate_appends_suffix(self) -> None:
        assert truncate("abcdefghij", 5, suffix="...") == "ab..."

    def test_truncate_keeps_short_values(self) -> None:
        assert truncate("abc", 5) == "abc"

    def test_sanitize_strips_control_characters(self) -> None:
        assert sanitize("hello\x00   world\n") == "hello world"

    def test_mask_email(self) -> None:
        assert mask_email("engineer@queryly.dev") == "en***@queryly.dev"


class TestPagination:
    """Pagination arithmetic."""

    def test_page_size_is_clamped(self) -> None:
        assert normalize_page_size(10_000) == 100
        assert normalize_page_size(0) == 20

    def test_offset_calculation(self) -> None:
        assert calculate_offset(3, 20) == 40

    def test_total_pages(self) -> None:
        assert calculate_total_pages(101, 20) == 6
        assert calculate_total_pages(0, 20) == 0

    def test_paginate_sequence(self) -> None:
        page = paginate_sequence(list(range(25)), page=2, page_size=10)

        assert page.items == list(range(10, 20))
        assert page.pagination.total_pages == 3
        assert page.pagination.has_next is True
        assert page.pagination.has_previous is True


class TestValidators:
    """Validation predicates."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("user@queryly.dev", True), ("user@localhost", False), ("nope", False)],
    )
    def test_is_valid_email(self, value: str, expected: bool) -> None:
        assert is_valid_email(value) is expected

    def test_coordinate_bounds(self) -> None:
        assert is_valid_coordinates(24.86, 67.01) is True
        assert is_valid_coordinates(91.0, 0.0) is False

    def test_ensure_not_blank_raises(self) -> None:
        with pytest.raises(ValidationFailedError):
            ensure_not_blank("   ", "query")

    def test_ensure_not_blank_returns_stripped_value(self) -> None:
        assert ensure_not_blank("  plumbers  ", "query") == "plumbers"
