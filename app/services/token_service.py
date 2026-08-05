"""Token issuance, verification and revocation.

JWTs are stateless, so signing out and rotating refresh tokens need a small
amount of server-side state. This service keeps that state in Redis, storing
only token identifiers (never the tokens themselves) with a TTL matching the
token's remaining lifetime, so the deny-list can never outgrow the tokens it
describes.

**Availability policy.** Refresh and reset tokens are long-lived and sensitive,
so their revocation checks *fail closed*: if Redis cannot answer, the token is
refused. Access tokens are short-lived and checked on every request, so their
check *fails open* — a cache outage must not lock every caller out of the API,
and an access token expires on its own within minutes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, settings
from app.core.constants import RESET_TOKEN_NAMESPACE, REVOKED_TOKEN_NAMESPACE
from app.core.exceptions import RevokedTokenError, ServiceUnavailableError
from app.core.logging import get_logger
from app.core.security import hash_value
from app.core.tokens import (
    TokenPayload,
    TokenType,
    create_access_token,
    create_refresh_token,
    create_reset_token,
    decode_token,
)

log = get_logger(__name__)

#: Value stored against a revoked identifier; only the key matters.
_REVOKED_MARKER: Final[str] = "1"

#: Atomically delete an account's outstanding reset token, but only when the
#: presented identifier is the one on record. A plain ``GETDEL`` would clear the
#: key whatever was presented, letting a stale or forged link cancel the reset
#: the legitimate holder is about to complete.
_CONSUME_IF_MATCHES: Final[str] = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass(frozen=True, slots=True)
class TokenPair:
    """A freshly minted access/refresh pair.

    Attributes:
        access_token: Encoded access token.
        refresh_token: Encoded refresh token.
        access_payload: Claims of the access token.
        refresh_payload: Claims of the refresh token.
    """

    access_token: str
    refresh_token: str
    access_payload: TokenPayload
    refresh_payload: TokenPayload


class TokenService:
    """Issues tokens and tracks the ones that have been revoked."""

    def __init__(self, cache: Redis | None = None, config: Settings | None = None) -> None:
        """Bind the service to a cache client.

        Args:
            cache: Redis client used for revocation state. When ``None`` the
                service still issues and verifies tokens, but cannot revoke.
            config: Settings instance. Defaults to the global singleton.
        """
        self._cache = cache
        self.settings = config or settings

    # ------------------------------------------------------------------
    # Issuing
    # ------------------------------------------------------------------
    def issue_pair(self, user_id: uuid.UUID) -> TokenPair:
        """Mint an access/refresh pair for an account.

        Args:
            user_id: Account the tokens are issued for.

        Returns:
            The encoded tokens and their payloads.
        """
        access_token, access_payload = create_access_token(user_id, config=self.settings)
        refresh_token, refresh_payload = create_refresh_token(user_id, config=self.settings)
        return TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            access_payload=access_payload,
            refresh_payload=refresh_payload,
        )

    def issue_reset_token(self, user_id: uuid.UUID) -> tuple[str, TokenPayload]:
        """Mint a password-reset token.

        Args:
            user_id: Account the token is issued for.

        Returns:
            The encoded token and its payload.
        """
        return create_reset_token(user_id, config=self.settings)

    # ------------------------------------------------------------------
    # Verifying
    # ------------------------------------------------------------------
    async def verify_access_token(self, token: str) -> TokenPayload:
        """Validate an access token, tolerating a cache outage.

        Args:
            token: Encoded access token.

        Returns:
            The validated payload.

        Raises:
            InvalidTokenError: If the token is malformed or of the wrong type.
            ExpiredTokenError: If the token has expired.
            RevokedTokenError: If the token is known to be revoked.
        """
        payload = decode_token(token, expected_type=TokenType.ACCESS, config=self.settings)
        if await self._is_revoked(payload.jti, fail_closed=False):
            raise RevokedTokenError("This session has been signed out.")
        return payload

    async def verify_refresh_token(self, token: str) -> TokenPayload:
        """Validate a refresh token, refusing it if revocation is unverifiable.

        Args:
            token: Encoded refresh token.

        Returns:
            The validated payload.

        Raises:
            InvalidTokenError: If the token is malformed or of the wrong type.
            ExpiredTokenError: If the token has expired.
            RevokedTokenError: If the token has been revoked.
            ServiceUnavailableError: If the cache cannot confirm the token is
                still live.
        """
        payload = decode_token(token, expected_type=TokenType.REFRESH, config=self.settings)
        if await self._is_revoked(payload.jti, fail_closed=True):
            raise RevokedTokenError("This refresh token is no longer valid.")
        return payload

    async def consume_reset_token(self, token: str) -> TokenPayload:
        """Validate a reset token and burn it so it cannot be replayed.

        Args:
            token: Encoded reset token.

        Returns:
            The validated payload.

        Raises:
            InvalidTokenError: If the token is malformed or of the wrong type.
            ExpiredTokenError: If the token has expired.
            RevokedTokenError: If the token was already used or superseded.
            ServiceUnavailableError: If the cache is unavailable, since a reset
                token that cannot be burnt must not be honoured.
        """
        payload = decode_token(token, expected_type=TokenType.RESET, config=self.settings)
        client = self._require_cache()

        try:
            claimed = await client.eval(  # type: ignore[misc]
                _CONSUME_IF_MATCHES, 1, self._reset_key(payload.subject), payload.jti
            )
        except (RedisError, OSError) as exc:
            log.opt(exception=exc).error("Redis unavailable while consuming a reset token")
            raise ServiceUnavailableError(
                "Password reset is temporarily unavailable. Please try again."
            ) from exc

        if not claimed:
            raise RevokedTokenError("This reset link has already been used or has expired.")
        return payload

    # ------------------------------------------------------------------
    # Revoking
    # ------------------------------------------------------------------
    async def revoke(self, payload: TokenPayload) -> bool:
        """Deny-list a token until its natural expiry.

        Args:
            payload: Claims of the token to revoke.

        Returns:
            ``True`` when the revocation was recorded. A cache outage is logged
            and reported as ``False`` rather than raised: sign-out must not
            fail, and access tokens expire on their own.
        """
        ttl = payload.ttl_seconds
        if ttl <= 0:
            return True
        if self._cache is None:
            log.warning("Cannot revoke token {}: no cache client bound", payload.jti)
            return False

        try:
            await self._cache.set(self._revoked_key(payload.jti), _REVOKED_MARKER, ex=ttl)
        except (RedisError, OSError) as exc:
            log.opt(exception=exc).error("Redis unavailable while revoking a token")
            return False
        return True

    async def register_reset_token(self, payload: TokenPayload) -> None:
        """Record a reset token as the only one valid for its account.

        Storing exactly one key per account means issuing a new reset token
        silently invalidates the previous one.

        Args:
            payload: Claims of the reset token.

        Raises:
            ServiceUnavailableError: If the cache is unavailable, since a token
                that cannot be tracked could not be single-use.
        """
        client = self._require_cache()
        try:
            await client.set(
                self._reset_key(payload.subject), payload.jti, ex=max(payload.ttl_seconds, 1)
            )
        except (RedisError, OSError) as exc:
            log.opt(exception=exc).error("Redis unavailable while storing a reset token")
            raise ServiceUnavailableError(
                "Password reset is temporarily unavailable. Please try again."
            ) from exc

    async def revoke_pair(self, access: TokenPayload | None, refresh: TokenPayload | None) -> None:
        """Revoke whichever of an access/refresh pair was supplied.

        Args:
            access: Claims of the access token, if available.
            refresh: Claims of the refresh token, if available.
        """
        for payload in (access, refresh):
            if payload is not None:
                await self.revoke(payload)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _is_revoked(self, jti: str, *, fail_closed: bool) -> bool:
        """Return whether a token identifier appears on the deny-list.

        Args:
            jti: Token identifier to look up.
            fail_closed: When ``True`` a cache outage is reported as "revoked";
                when ``False`` the token is allowed through.

        Returns:
            Whether the token must be refused.

        Raises:
            ServiceUnavailableError: If the cache is unreachable and the caller
                asked to fail closed.
        """
        if self._cache is None:
            if fail_closed:
                raise ServiceUnavailableError("Token validation is temporarily unavailable.")
            log.warning("Skipping revocation check for {}: no cache client bound", jti)
            return False

        try:
            return bool(await self._cache.exists(self._revoked_key(jti)))
        except (RedisError, OSError) as exc:
            if fail_closed:
                log.opt(exception=exc).error("Redis unavailable during a revocation check")
                raise ServiceUnavailableError(
                    "Token validation is temporarily unavailable."
                ) from exc
            log.warning("Revocation check skipped, cache unreachable: {}", type(exc).__name__)
            return False

    def _require_cache(self) -> Redis:
        """Return the cache client or fail.

        Raises:
            ServiceUnavailableError: If no client is bound.
        """
        if self._cache is None:
            raise ServiceUnavailableError("This operation requires the cache to be available.")
        return self._cache

    def _revoked_key(self, jti: str) -> str:
        """Return the deny-list key for a token identifier."""
        return f"{self.settings.REDIS_KEY_PREFIX}:{REVOKED_TOKEN_NAMESPACE}:{jti}"

    def _reset_key(self, subject: str) -> str:
        """Return the key holding an account's outstanding reset-token id.

        There is exactly one key per account, and it stores the ``jti`` of the
        most recently issued token: consuming it is a single atomic ``GETDEL``,
        and issuing a new token overwrites — and therefore invalidates — the
        previous one. The subject is hashed so no account identifier appears in
        a key name.
        """
        return (
            f"{self.settings.REDIS_KEY_PREFIX}:{RESET_TOKEN_NAMESPACE}:{hash_value(subject)[:32]}"
        )


__all__ = ["TokenPair", "TokenService"]
