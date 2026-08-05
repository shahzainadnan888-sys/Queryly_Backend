"""JSON Web Token creation and verification.

This module owns the cryptographic contract only: it mints signed tokens and
turns an opaque string back into a validated payload. Revocation state lives in
Redis and is handled one layer up, in
:class:`~app.services.token_service.TokenService`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final

import jwt
from jwt import (
    ExpiredSignatureError,
    ImmatureSignatureError,
    InvalidAudienceError,
    InvalidIssuerError,
)
from jwt import (
    InvalidTokenError as PyJWTInvalidTokenError,
)

from app.core.config import Settings, settings
from app.core.exceptions import ExpiredTokenError, InvalidTokenError
from app.core.logging import get_logger
from app.utils.datetime_utils import utc_now

log = get_logger(__name__)

#: Claims every Queryly token must carry.
_REQUIRED_CLAIMS: Final[tuple[str, ...]] = ("sub", "exp", "iat", "jti", "type")


class TokenType(StrEnum):
    """Purpose a token was minted for.

    The type is part of the signed payload and is checked on every decode, so a
    refresh token can never be replayed as an access token.
    """

    ACCESS = "access"
    REFRESH = "refresh"
    RESET = "reset"


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Validated claims of a decoded token.

    Attributes:
        subject: Identifier of the account the token was issued for.
        token_type: Purpose the token was minted for.
        jti: Unique token identifier, used for revocation.
        issued_at: Issue time in UTC.
        expires_at: Expiry time in UTC.
        claims: The complete decoded claim set.
    """

    subject: str
    token_type: TokenType
    jti: str
    issued_at: datetime
    expires_at: datetime
    claims: dict[str, Any]

    @property
    def user_id(self) -> uuid.UUID:
        """Return the subject parsed as a UUID.

        Raises:
            InvalidTokenError: If the subject is not a UUID.
        """
        try:
            return uuid.UUID(self.subject)
        except (ValueError, AttributeError, TypeError) as exc:
            raise InvalidTokenError("The token subject is malformed.") from exc

    @property
    def ttl_seconds(self) -> int:
        """Return the seconds remaining before the token expires, floored at 0."""
        return max(0, int((self.expires_at - utc_now()).total_seconds()))


def create_token(
    subject: str | uuid.UUID,
    *,
    token_type: TokenType,
    expires_in_seconds: int,
    extra_claims: dict[str, Any] | None = None,
    config: Settings | None = None,
) -> tuple[str, TokenPayload]:
    """Mint a signed token and return it alongside its payload.

    Args:
        subject: Account the token is issued for.
        token_type: Purpose of the token.
        expires_in_seconds: Lifetime of the token.
        extra_claims: Additional non-reserved claims to embed.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        A ``(encoded_token, payload)`` pair; the payload gives the caller the
        ``jti`` and expiry without having to decode what it just signed.
    """
    config = config or settings
    issued_at = utc_now()
    expires_at = datetime.fromtimestamp(int(issued_at.timestamp()) + expires_in_seconds, tz=UTC)
    jti = str(uuid.uuid4())

    claims: dict[str, Any] = {
        **(extra_claims or {}),
        "sub": str(subject),
        "type": token_type.value,
        "jti": jti,
        "iat": int(issued_at.timestamp()),
        "nbf": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
        "iss": config.JWT_ISSUER,
        "aud": config.JWT_AUDIENCE,
    }
    encoded = jwt.encode(claims, config.jwt_signing_key, algorithm=config.JWT_ALGORITHM)

    return encoded, TokenPayload(
        subject=str(subject),
        token_type=token_type,
        jti=jti,
        issued_at=issued_at,
        expires_at=expires_at,
        claims=claims,
    )


def create_access_token(
    subject: str | uuid.UUID,
    *,
    extra_claims: dict[str, Any] | None = None,
    config: Settings | None = None,
) -> tuple[str, TokenPayload]:
    """Mint a short-lived access token.

    Args:
        subject: Account the token is issued for.
        extra_claims: Additional claims to embed.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The encoded token and its payload.
    """
    config = config or settings
    return create_token(
        subject,
        token_type=TokenType.ACCESS,
        expires_in_seconds=config.access_token_ttl_seconds,
        extra_claims=extra_claims,
        config=config,
    )


def create_refresh_token(
    subject: str | uuid.UUID,
    *,
    extra_claims: dict[str, Any] | None = None,
    config: Settings | None = None,
) -> tuple[str, TokenPayload]:
    """Mint a long-lived refresh token.

    Args:
        subject: Account the token is issued for.
        extra_claims: Additional claims to embed.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The encoded token and its payload.
    """
    config = config or settings
    return create_token(
        subject,
        token_type=TokenType.REFRESH,
        expires_in_seconds=config.refresh_token_ttl_seconds,
        extra_claims=extra_claims,
        config=config,
    )


def create_reset_token(
    subject: str | uuid.UUID,
    *,
    extra_claims: dict[str, Any] | None = None,
    config: Settings | None = None,
) -> tuple[str, TokenPayload]:
    """Mint a single-use password-reset token.

    Args:
        subject: Account the token is issued for.
        extra_claims: Additional claims to embed.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The encoded token and its payload.
    """
    config = config or settings
    return create_token(
        subject,
        token_type=TokenType.RESET,
        expires_in_seconds=config.reset_token_ttl_seconds,
        extra_claims=extra_claims,
        config=config,
    )


def decode_token(
    token: str,
    *,
    expected_type: TokenType | None = None,
    config: Settings | None = None,
) -> TokenPayload:
    """Verify a token's signature and claims and return its payload.

    Args:
        token: Encoded token supplied by the caller.
        expected_type: Purpose the token must have been minted for.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The validated payload.

    Raises:
        ExpiredTokenError: If the token is past its expiry.
        InvalidTokenError: If the token is malformed, mis-signed, issued by
            another party, or of the wrong type.
    """
    config = config or settings
    if not token or not token.strip():
        raise InvalidTokenError("A token is required.")

    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            config.jwt_signing_key,
            algorithms=[config.JWT_ALGORITHM],
            issuer=config.JWT_ISSUER,
            audience=config.JWT_AUDIENCE,
            leeway=config.JWT_LEEWAY_SECONDS,
            options={
                "require": list(_REQUIRED_CLAIMS),
                "verify_signature": True,
                "verify_exp": True,
                "verify_nbf": True,
                "verify_iat": True,
                "verify_aud": True,
                "verify_iss": True,
            },
        )
    except ExpiredSignatureError as exc:
        raise ExpiredTokenError() from exc
    except (InvalidAudienceError, InvalidIssuerError) as exc:
        log.warning("Rejected a token minted for another service: {}", type(exc).__name__)
        raise InvalidTokenError() from exc
    except ImmatureSignatureError as exc:
        raise InvalidTokenError("The token is not valid yet.") from exc
    except PyJWTInvalidTokenError as exc:
        log.warning("Rejected a malformed token: {}", type(exc).__name__)
        raise InvalidTokenError() from exc

    payload = _to_payload(claims)
    if expected_type is not None and payload.token_type is not expected_type:
        log.warning(
            "Rejected a '{}' token where '{}' was required",
            payload.token_type.value,
            expected_type.value,
        )
        raise InvalidTokenError(f"A {expected_type.value} token is required.")
    return payload


def verify_token(
    token: str, *, expected_type: TokenType | None = None, config: Settings | None = None
) -> bool:
    """Return whether a token passes every signature and claim check.

    Args:
        token: Encoded token to inspect.
        expected_type: Purpose the token must have been minted for.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        ``True`` when :func:`decode_token` would succeed.
    """
    try:
        decode_token(token, expected_type=expected_type, config=config)
    except (InvalidTokenError, ExpiredTokenError):
        return False
    return True


def _to_payload(claims: dict[str, Any]) -> TokenPayload:
    """Convert a decoded claim set into a :class:`TokenPayload`.

    Args:
        claims: Claims returned by :func:`jwt.decode`.

    Returns:
        The structured payload.

    Raises:
        InvalidTokenError: If a required claim is unusable.
    """
    try:
        token_type = TokenType(claims["type"])
    except (KeyError, ValueError) as exc:
        raise InvalidTokenError("The token type is unrecognised.") from exc

    try:
        issued_at = datetime.fromtimestamp(int(claims["iat"]), tz=UTC)
        expires_at = datetime.fromtimestamp(int(claims["exp"]), tz=UTC)
    except (KeyError, TypeError, ValueError, OSError, OverflowError) as exc:
        raise InvalidTokenError("The token timestamps are malformed.") from exc

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise InvalidTokenError("The token subject is missing.")

    return TokenPayload(
        subject=subject,
        token_type=token_type,
        jti=str(claims["jti"]),
        issued_at=issued_at,
        expires_at=expires_at,
        claims=claims,
    )


__all__ = [
    "TokenPayload",
    "TokenType",
    "create_access_token",
    "create_refresh_token",
    "create_reset_token",
    "create_token",
    "decode_token",
    "verify_token",
]
