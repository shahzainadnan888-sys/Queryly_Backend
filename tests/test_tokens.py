"""Tests for JWT creation, decoding and claim validation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import jwt
import pytest

from app.core.config import Settings, get_settings
from app.core.exceptions import ExpiredTokenError, InvalidTokenError
from app.core.tokens import (
    TokenType,
    create_access_token,
    create_refresh_token,
    create_reset_token,
    create_token,
    decode_token,
    verify_token,
)

USER_ID = uuid.uuid4()


@pytest.fixture(scope="module")
def config() -> Settings:
    """Return the settings used to sign the tokens under test."""
    return get_settings()


def raw_claims(token: str, config: Settings) -> dict[str, object]:
    """Decode a token without verifying it, to inspect its claims."""
    return jwt.decode(
        token,
        config.jwt_signing_key,
        algorithms=[config.JWT_ALGORITHM],
        audience=config.JWT_AUDIENCE,
        options={"verify_exp": False},
    )


class TestCreation:
    """Every minted token carries the claims the decoder requires."""

    def test_access_token_round_trips(self, config: Settings) -> None:
        token, payload = create_access_token(USER_ID, config=config)
        decoded = decode_token(token, expected_type=TokenType.ACCESS, config=config)

        assert decoded.user_id == USER_ID
        assert decoded.jti == payload.jti
        assert decoded.token_type is TokenType.ACCESS

    def test_refresh_token_round_trips(self, config: Settings) -> None:
        token, _ = create_refresh_token(USER_ID, config=config)

        assert (
            decode_token(token, expected_type=TokenType.REFRESH, config=config).user_id == USER_ID
        )

    def test_reset_token_round_trips(self, config: Settings) -> None:
        token, _ = create_reset_token(USER_ID, config=config)

        assert decode_token(token, expected_type=TokenType.RESET, config=config).user_id == USER_ID

    def test_required_claims_are_present(self, config: Settings) -> None:
        token, _ = create_access_token(USER_ID, config=config)

        assert set(raw_claims(token, config)) >= {
            "sub",
            "exp",
            "iat",
            "nbf",
            "jti",
            "type",
            "iss",
            "aud",
        }

    def test_each_token_has_a_unique_identifier(self, config: Settings) -> None:
        _, first = create_access_token(USER_ID, config=config)
        _, second = create_access_token(USER_ID, config=config)

        assert first.jti != second.jti

    def test_lifetimes_follow_the_configuration(self, config: Settings) -> None:
        _, access = create_access_token(USER_ID, config=config)
        _, refresh = create_refresh_token(USER_ID, config=config)

        assert access.ttl_seconds <= config.access_token_ttl_seconds
        assert refresh.ttl_seconds > access.ttl_seconds

    def test_extra_claims_cannot_override_reserved_ones(self, config: Settings) -> None:
        token, _ = create_token(
            USER_ID,
            token_type=TokenType.ACCESS,
            expires_in_seconds=60,
            extra_claims={"type": "refresh", "sub": "attacker", "role": "admin"},
            config=config,
        )
        decoded = decode_token(token, config=config)

        assert decoded.token_type is TokenType.ACCESS
        assert decoded.user_id == USER_ID
        assert decoded.claims["role"] == "admin"


class TestDecoding:
    """Malformed, foreign and mistyped tokens are refused."""

    def test_token_type_is_enforced(self, config: Settings) -> None:
        token, _ = create_refresh_token(USER_ID, config=config)

        with pytest.raises(InvalidTokenError, match="access token is required"):
            decode_token(token, expected_type=TokenType.ACCESS, config=config)

    def test_reset_token_cannot_be_used_as_an_access_token(self, config: Settings) -> None:
        token, _ = create_reset_token(USER_ID, config=config)

        with pytest.raises(InvalidTokenError):
            decode_token(token, expected_type=TokenType.ACCESS, config=config)

    def test_expired_tokens_are_reported_as_expired(self, config: Settings) -> None:
        token, _ = create_token(
            USER_ID, token_type=TokenType.ACCESS, expires_in_seconds=-3600, config=config
        )

        with pytest.raises(ExpiredTokenError):
            decode_token(token, config=config)

    @pytest.mark.parametrize(
        "token", ["", "   ", "not.a.token", "a.b", "eyJhbGciOiJIUzI1NiJ9.e30.bad-signature"]
    )
    def test_malformed_tokens_are_refused(self, token: str, config: Settings) -> None:
        with pytest.raises(InvalidTokenError):
            decode_token(token, config=config)

    def test_a_token_signed_with_another_key_is_refused(self, config: Settings) -> None:
        forged = jwt.encode(
            {
                "sub": str(USER_ID),
                "type": "access",
                "jti": str(uuid.uuid4()),
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int(datetime.now(UTC).timestamp()) + 600,
                "iss": config.JWT_ISSUER,
                "aud": config.JWT_AUDIENCE,
            },
            "an-attacker-controlled-key",
            algorithm="HS256",
        )

        with pytest.raises(InvalidTokenError):
            decode_token(forged, config=config)

    def test_an_unsigned_token_is_refused(self, config: Settings) -> None:
        unsigned = jwt.encode(
            {"sub": str(USER_ID), "type": "access", "jti": "x", "iat": 0, "exp": 9_999_999_999},
            key="",
            algorithm="none",
        )

        with pytest.raises(InvalidTokenError):
            decode_token(unsigned, config=config)

    def test_a_token_for_another_audience_is_refused(self, config: Settings) -> None:
        foreign = config.model_copy(update={"JWT_AUDIENCE": "someone-else"})
        token, _ = create_access_token(USER_ID, config=foreign)

        with pytest.raises(InvalidTokenError):
            decode_token(token, config=config)

    def test_a_token_from_another_issuer_is_refused(self, config: Settings) -> None:
        foreign = config.model_copy(update={"JWT_ISSUER": "someone-else"})
        token, _ = create_access_token(USER_ID, config=foreign)

        with pytest.raises(InvalidTokenError):
            decode_token(token, config=config)

    def test_a_token_missing_required_claims_is_refused(self, config: Settings) -> None:
        incomplete = jwt.encode(
            {"sub": str(USER_ID), "iss": config.JWT_ISSUER, "aud": config.JWT_AUDIENCE},
            config.jwt_signing_key,
            algorithm=config.JWT_ALGORITHM,
        )

        with pytest.raises(InvalidTokenError):
            decode_token(incomplete, config=config)

    def test_a_non_uuid_subject_is_refused(self, config: Settings) -> None:
        token, _ = create_access_token("not-a-uuid", config=config)
        payload = decode_token(token, config=config)

        with pytest.raises(InvalidTokenError, match="subject is malformed"):
            _ = payload.user_id


class TestVerifyToken:
    """The boolean helper mirrors the raising decoder."""

    def test_a_valid_token_verifies(self, config: Settings) -> None:
        token, _ = create_access_token(USER_ID, config=config)

        assert verify_token(token, expected_type=TokenType.ACCESS, config=config) is True

    def test_a_mistyped_token_does_not_verify(self, config: Settings) -> None:
        token, _ = create_refresh_token(USER_ID, config=config)

        assert verify_token(token, expected_type=TokenType.ACCESS, config=config) is False

    def test_an_expired_token_does_not_verify(self, config: Settings) -> None:
        token, _ = create_token(
            USER_ID, token_type=TokenType.ACCESS, expires_in_seconds=-3600, config=config
        )

        assert verify_token(token, config=config) is False

    def test_expiry_is_tolerated_within_the_configured_leeway(self, config: Settings) -> None:
        """Clock skew of a few seconds must not invalidate a fresh token."""
        token, _ = create_token(
            USER_ID, token_type=TokenType.ACCESS, expires_in_seconds=-1, config=config
        )

        assert verify_token(token, config=config) is True
