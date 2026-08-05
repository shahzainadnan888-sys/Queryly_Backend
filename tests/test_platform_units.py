"""Unit tests for the final milestone: sanitisation, startup checks, history.

Everything here is hermetic. The sanitisation and startup checks need no
infrastructure at all; the history scoping is checked against the type
constants rather than a database, because what matters is which search types
each module claims — the boundary that keeps clearing one history from emptying
the other.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from app import __version__
from app.common.enums import FavoriteType, SearchType
from app.core.config import AppEnv, get_settings
from app.core.sanitization import (
    sanitize_filename,
    sanitize_for_log,
    sanitize_mapping,
    sanitize_search_term,
    sanitize_text,
    strip_markup,
)
from app.core.startup import CheckLevel, check_configuration
from app.services.history_service import MAP_SEARCH_TYPES, WEB_SEARCH_TYPES

SETTINGS = get_settings()


class TestMarkupStripping:
    """Executable fragments are removed; ordinary prose is not."""

    @pytest.mark.parametrize(
        "payload",
        [
            "<script>alert(1)</script>",
            "<SCRIPT SRC=evil.js></SCRIPT>",
            "<iframe src='evil'></iframe>",
            "<img src=x onerror='steal()'>",
            "javascript:alert(1)",
            "data:text/html;base64,PHNjcmlwdD4=",
        ],
    )
    def test_executable_fragments_are_removed(self, payload: str) -> None:
        cleaned = strip_markup(payload)

        assert "script" not in cleaned.lower()
        assert "javascript:" not in cleaned.lower()
        assert "onerror" not in cleaned.lower()

    @pytest.mark.parametrize(
        "text",
        [
            "O'Brien's Café",
            "a < b and b > c",
            "50% off — today only",
            "C++ & Rust",
            "naïve résumé 北京",
        ],
    )
    def test_ordinary_text_survives(self, text: str) -> None:
        """A name with an apostrophe is a name, not an attack."""
        assert sanitize_text(text) == text

    def test_unicode_is_normalised(self) -> None:
        """Two visually identical strings must store identically."""
        composed = sanitize_text("café")
        precomposed = sanitize_text("café")

        assert composed == precomposed

    def test_control_characters_go(self) -> None:
        assert sanitize_text("hello\x00\x07world") == "helloworld"

    def test_whitespace_is_collapsed(self) -> None:
        assert sanitize_text("  too   much\n\nspace  ") == "too much space"

    def test_length_is_bounded(self) -> None:
        assert len(sanitize_text("x" * 5000, max_length=100)) <= 100


class TestLogSafety:
    """Nothing a caller sends can forge a second log line."""

    def test_newlines_are_removed(self) -> None:
        forged = "ok\nINFO | attacker | granted admin"

        assert "\n" not in sanitize_for_log(forged)

    def test_carriage_returns_are_removed(self) -> None:
        assert "\r" not in sanitize_for_log("a\r\nb")

    def test_output_is_bounded(self) -> None:
        assert len(sanitize_for_log("x" * 1000, max_length=50)) <= 50

    def test_non_strings_are_accepted(self) -> None:
        assert sanitize_for_log(42) == "42"


class TestFilenameSafety:
    """A filename derived from user input cannot escape its directory."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("../../etc/passwd", "passwd"),
            ("..\\..\\windows\\system32", "system32"),
            ("/absolute/path/file.png", "file.png"),
            ("normal-name_1.jpg", "normal-name_1.jpg"),
        ],
    )
    def test_paths_are_reduced_to_a_name(self, value: str, expected: str) -> None:
        assert sanitize_filename(value) == expected

    def test_a_name_that_sanitises_to_nothing_falls_back(self) -> None:
        assert sanitize_filename("../..", fallback="upload") == "upload"

    def test_odd_characters_become_underscores(self) -> None:
        assert sanitize_filename("my file;rm -rf.png") == "my_file_rm_-rf.png"


class TestSearchTermSafety:
    """Wildcards are neutralised so a literal search stays literal."""

    def test_percent_is_escaped(self) -> None:
        assert sanitize_search_term("100%") == "100\\%"

    def test_underscore_is_escaped(self) -> None:
        assert sanitize_search_term("user_id") == "user\\_id"

    def test_ordinary_terms_are_untouched(self) -> None:
        assert sanitize_search_term("bitcoin price") == "bitcoin price"


class TestMappingSanitisation:
    """Free-form metadata keeps its shape and loses its payloads."""

    def test_nested_strings_are_cleaned(self) -> None:
        cleaned = sanitize_mapping(
            {
                "name": "<script>x</script>Ali Plumbing",
                "contact": {"phone": "+92 300 1234567", "note": "<iframe/>"},
                "tags": ["<script>a</script>", "open"],
                "rating": 4.5,
                "verified": True,
            }
        )

        assert cleaned["name"] == "Ali Plumbing"
        assert cleaned["contact"]["note"] == ""
        assert cleaned["tags"] == ["", "open"]
        assert cleaned["rating"] == 4.5
        assert cleaned["verified"] is True

    def test_the_shape_is_preserved(self) -> None:
        payload = {"a": {"b": {"c": "d"}}}

        assert sanitize_mapping(payload) == payload


class TestHistoryScoping:
    """The two histories claim disjoint search types."""

    def test_map_searches_belong_to_the_maps_module(self) -> None:
        assert SearchType.MAP in MAP_SEARCH_TYPES

    def test_web_searches_exclude_map_searches(self) -> None:
        assert SearchType.MAP not in WEB_SEARCH_TYPES

    def test_every_type_belongs_to_exactly_one_module(self) -> None:
        """A type in neither list would be invisible; in both, deleted twice."""
        for search_type in SearchType:
            assert (search_type in MAP_SEARCH_TYPES) != (search_type in WEB_SEARCH_TYPES)

    def test_the_web_scope_covers_the_ordinary_categories(self) -> None:
        assert {SearchType.WEB, SearchType.NEWS, SearchType.FINANCE} <= set(WEB_SEARCH_TYPES)


class TestFavoriteTypes:
    """Every category the product promises exists."""

    @pytest.mark.parametrize(
        "name",
        ["business", "place", "property", "hotel", "restaurant", "conversation", "search"],
    )
    def test_the_documented_categories_exist(self, name: str) -> None:
        assert name in {favorite_type.value for favorite_type in FavoriteType}


class TestVersion:
    """The version the service reports is the version that was packaged."""

    def test_the_package_and_project_versions_agree(self) -> None:
        """``pyproject.toml`` is not in the runtime image, so drift is invisible there."""
        pyproject = tomllib.loads(
            (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        )

        assert pyproject["project"]["version"] == __version__

    def test_the_settings_default_reports_the_package_version(self) -> None:
        assert __version__ == SETTINGS.APP_VERSION


class TestStartupChecks:
    """Configuration mistakes are caught before anything connects."""

    def test_a_sane_configuration_passes(self) -> None:
        report = check_configuration(SETTINGS)

        assert report.ok is True

    def test_a_placeholder_secret_is_fatal(self) -> None:
        """The example key must never reach a running service."""
        config = SETTINGS.model_copy(
            update={"SECRET_KEY": "change-me-to-a-long-random-value-of-32-chars-or-more"}
        )

        report = check_configuration(config)

        assert [result.name for result in report.fatal] == ["signing_key"]

    def test_debug_in_production_is_fatal(self) -> None:
        config = SETTINGS.model_copy(update={"APP_ENV": AppEnv.PRODUCTION, "DEBUG": True})

        report = check_configuration(config)

        assert "debug" in {result.name for result in report.fatal}

    def test_wildcard_cors_is_fatal_in_production_only(self) -> None:
        production = check_configuration(
            SETTINGS.model_copy(update={"APP_ENV": AppEnv.PRODUCTION, "CORS_ORIGINS": ["*"]})
        )
        development = check_configuration(
            SETTINGS.model_copy(update={"APP_ENV": AppEnv.DEVELOPMENT, "CORS_ORIGINS": ["*"]})
        )

        assert "cors" in {result.name for result in production.fatal}
        assert "cors" not in {result.name for result in development.fatal}

    def test_disabled_rate_limiting_is_flagged(self) -> None:
        report = check_configuration(SETTINGS.model_copy(update={"RATE_LIMIT_ENABLED": False}))

        assert "rate_limit" in {result.name for result in report.results}

    def test_a_placeholder_contact_is_flagged(self) -> None:
        """Nominatim blocks clients it cannot contact."""
        config = SETTINGS.model_copy(
            update={"APP_ENV": AppEnv.PRODUCTION, "USER_AGENT": "Queryly/1.0 (contact@example.com)"}
        )

        report = check_configuration(config)

        assert "user_agent" in {result.name for result in report.fatal}

    def test_missing_provider_keys_are_advisory(self) -> None:
        """Running without web search is a choice, not a misconfiguration."""
        config = SETTINGS.model_copy(update={"SEARCH_API_KEY": None})

        report = check_configuration(config)
        finding = next(item for item in report.results if item.name == "search_provider")

        assert finding.level is CheckLevel.INFO
        assert report.ok is True

    def test_every_finding_says_what_to_do(self) -> None:
        report = check_configuration(
            SETTINGS.model_copy(
                update={"APP_ENV": AppEnv.PRODUCTION, "DEBUG": True, "CORS_ORIGINS": ["*"]}
            )
        )

        assert all(len(result.message) > 20 for result in report.results)
