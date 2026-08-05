"""Tests for password hashing and the strength policy."""

from __future__ import annotations

import pytest

from app.core.exceptions import WeakPasswordError
from app.core.password import (
    check_password_strength,
    hash_password,
    needs_rehash,
    validate_password_strength,
    verify_password,
)

VALID_PASSWORD = "Str0ng!Passw0rd"


class TestHashing:
    """Argon2id digests are salted, verifiable and opaque."""

    def test_hash_uses_argon2id(self) -> None:
        assert hash_password(VALID_PASSWORD).startswith("$argon2id$")

    def test_hash_never_contains_the_password(self) -> None:
        assert VALID_PASSWORD not in hash_password(VALID_PASSWORD)

    def test_hashes_are_salted(self) -> None:
        assert hash_password(VALID_PASSWORD) != hash_password(VALID_PASSWORD)

    def test_verify_accepts_the_original_password(self) -> None:
        assert verify_password(VALID_PASSWORD, hash_password(VALID_PASSWORD)) is True

    def test_verify_rejects_a_different_password(self) -> None:
        assert verify_password("Wr0ng!Passw0rd", hash_password(VALID_PASSWORD)) is False

    def test_verify_is_case_sensitive(self) -> None:
        assert verify_password(VALID_PASSWORD.lower(), hash_password(VALID_PASSWORD)) is False

    def test_verify_without_a_digest_still_returns_false(self) -> None:
        assert verify_password(VALID_PASSWORD, None) is False

    def test_verify_rejects_a_malformed_digest(self) -> None:
        assert verify_password(VALID_PASSWORD, "not-a-digest") is False

    def test_empty_password_cannot_be_hashed(self) -> None:
        with pytest.raises(WeakPasswordError):
            hash_password("")

    def test_current_parameters_do_not_need_a_rehash(self) -> None:
        assert needs_rehash(hash_password(VALID_PASSWORD)) is False

    def test_weaker_parameters_need_a_rehash(self) -> None:
        legacy = (
            "$argon2id$v=19$m=8,t=1,p=1$c29tZXNhbHRzYWx0$"
            "5S5Sm1FKS0GJ4S0zFvBHkkmJ0J6oQ8V0lNQmvUq1n1o"
        )
        assert needs_rehash(legacy) is True


class TestStrengthPolicy:
    """Passwords must be long enough and mix four character classes."""

    def test_a_compliant_password_passes(self) -> None:
        result = check_password_strength(VALID_PASSWORD)

        assert result.valid is True
        assert result.failures == ()

    @pytest.mark.parametrize(
        ("password", "reason"),
        [
            ("Sh0rt!", "at least 8"),
            ("nouppercase1!", "uppercase"),
            ("NOLOWERCASE1!", "lowercase"),
            ("NoNumbers!!", "number"),
            ("NoSpecial123", "special"),
        ],
    )
    def test_each_rule_is_reported(self, password: str, reason: str) -> None:
        result = check_password_strength(password)

        assert result.valid is False
        assert any(reason in failure for failure in result.failures)

    def test_every_failure_is_reported_at_once(self) -> None:
        result = check_password_strength("abc")

        assert len(result.failures) >= 4

    def test_common_passwords_are_refused(self) -> None:
        assert check_password_strength("Password123").valid is False

    def test_surrounding_whitespace_is_refused(self) -> None:
        result = check_password_strength(f" {VALID_PASSWORD} ")

        assert result.valid is False
        assert any("whitespace" in failure for failure in result.failures)

    def test_overlong_passwords_are_refused(self) -> None:
        assert check_password_strength("Aa1!" * 40).valid is False

    def test_validate_returns_the_password_unchanged(self) -> None:
        assert validate_password_strength(VALID_PASSWORD) == VALID_PASSWORD

    def test_validate_raises_with_field_details(self) -> None:
        with pytest.raises(WeakPasswordError) as exc_info:
            validate_password_strength("weak")

        details = exc_info.value.details
        assert details
        assert all(item["field"] == "password" for item in details)

    def test_unicode_passwords_are_supported(self) -> None:
        password = "Pässw0rd!Ünïcode"

        assert check_password_strength(password).valid is True
        assert verify_password(password, hash_password(password)) is True
