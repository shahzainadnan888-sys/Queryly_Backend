"""Durable lifecycle for the long-lived credentials issued to an account.

Three credentials outlive a request: the refresh token that mints access
tokens, the link mailed to reset a password, and the link mailed to confirm an
address. Each is recorded here, as a digest, in the database.

**Why the database and not Redis.** The existing deny-list keeps *access*-token
revocation in the cache, where a short lifetime makes a miss harmless. A
refresh token lives for weeks and a reset link authorises taking over an
account, so their revocation state must survive a cache flush — a `FLUSHALL`
that silently un-revokes every session a user signed out of is a security
failure, not a cache miss.

**Why opaque tokens for reset and verification.** These are single-use and are
consumed by presenting them, so there is nothing a signed claim buys: the row
has to be read either way to check it has not already been spent. An opaque
random string cannot be decoded, cannot leak a user id if it ends up in a
server log or a referrer header, and is invalidated by deleting a row.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.core.config import Settings
from app.core.constants import (
    EMAIL_VERIFICATION_TTL_HOURS,
    OPAQUE_TOKEN_BYTES,
    PASSWORD_RESET_TTL_MINUTES,
    USER_AGENT_MAX_LENGTH,
)
from app.core.exceptions import InvalidTokenError, RevokedTokenError
from app.core.security import generate_token
from app.models.auth_token import (
    EmailVerificationToken,
    PasswordResetToken,
    RefreshToken,
)
from app.repositories.auth_token_repository import (
    PasswordResetRepository,
    RefreshTokenRepository,
    VerificationRepository,
)
from app.services.base import BaseService
from app.utils.datetime_utils import utc_now


@dataclass(frozen=True, slots=True)
class IssuedLink:
    """A single-use credential and when it stops working.

    Attributes:
        token: The raw credential. This is the only moment it exists in plain
            text; only its digest is stored.
        expires_at: When it stops being accepted, in UTC.
        expires_in: The same, as seconds from now, for a client to count down.
    """

    token: str
    expires_at: datetime
    expires_in: int


class CredentialService(BaseService):
    """Records, verifies and revokes the credentials issued to an account."""

    def __init__(
        self,
        *,
        refresh_tokens: RefreshTokenRepository,
        password_resets: PasswordResetRepository,
        verifications: VerificationRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the repositories backing each credential table.

        Args:
            refresh_tokens: Repository over issued refresh tokens.
            password_resets: Repository over outstanding reset links.
            verifications: Repository over outstanding verification links.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=refresh_tokens.session, config=config)
        self.refresh_tokens = refresh_tokens
        self.password_resets = password_resets
        self.verifications = verifications

    # ------------------------------------------------------------------
    # Refresh tokens
    # ------------------------------------------------------------------
    async def record_refresh_token(
        self,
        *,
        user_id: uuid.UUID,
        token: str,
        expires_at: datetime,
        user_agent: str | None = None,
    ) -> RefreshToken:
        """Record a freshly issued refresh token as a live session.

        Args:
            user_id: Account the token belongs to.
            token: The encoded token; only its digest is stored.
            expires_at: When the token expires, in UTC.
            user_agent: Client that asked for it, to help a user recognise the
                session later. Truncated rather than rejected — an unusable
                ``User-Agent`` is not a reason to fail a sign-in.

        Returns:
            The persisted session row.
        """
        return await self.refresh_tokens.issue(
            user_id=user_id,
            raw_token=token,
            expires_at=expires_at,
            user_agent=(user_agent or None) and user_agent[:USER_AGENT_MAX_LENGTH],
        )

    async def rotate_refresh_token(self, token: str) -> RefreshToken:
        """Spend a refresh token, confirming it was live.

        Rotation is the security property that makes a stolen refresh token
        short-lived: presenting one revokes it, so the thief and the legitimate
        holder cannot both keep refreshing. A token that is already revoked is
        therefore a replay, and is refused.

        Args:
            token: The encoded refresh token as presented.

        Returns:
            The row that was just revoked.

        Raises:
            InvalidTokenError: If no session was ever issued for this token.
            RevokedTokenError: If it was already rotated, revoked or expired.
        """
        row = await self.refresh_tokens.get_by_token(token)
        if row is None:
            # A well-formed JWT with no session row means the row was pruned or
            # the token was minted by something that never recorded it. Either
            # way it cannot be honoured.
            raise InvalidTokenError("This refresh token is not a recognised session.")
        if not row.is_usable:
            self.log.warning(
                "Replayed refresh token for account {} (revoked={}, expired={})",
                row.user_id,
                row.revoked,
                row.is_expired,
            )
            raise RevokedTokenError("This refresh token is no longer valid.")

        row.revoke()
        await self.session.flush()
        return row

    async def revoke_refresh_token(self, token: str) -> bool:
        """Revoke one session, if it is still live.

        Signing out is best-effort: an unknown or already-spent token is not an
        error, because the caller's intent — that this session stops working —
        already holds.

        Args:
            token: The encoded refresh token.

        Returns:
            ``True`` when a live session was revoked.
        """
        row = await self.refresh_tokens.get_by_token(token)
        if row is None or row.revoked:
            return False
        row.revoke()
        await self.session.flush()
        return True

    async def revoke_all_sessions(self, user_id: uuid.UUID) -> int:
        """End every live session an account holds.

        Called after a password change, a reset and account closure. If a
        password was changed because it was compromised, leaving the attacker's
        refresh token working would defeat the point of changing it.

        Args:
            user_id: Account whose sessions end.

        Returns:
            The number of sessions revoked.
        """
        revoked = await self.refresh_tokens.revoke_all_for_user(user_id)
        if revoked:
            self.log.info("Revoked {} session(s) for account {}", revoked, user_id)
        return revoked

    async def active_sessions(self, user_id: uuid.UUID) -> list[RefreshToken]:
        """Return an account's live sessions, newest first.

        Args:
            user_id: Account to inspect.

        Returns:
            The unrevoked, unexpired sessions.
        """
        return list(await self.refresh_tokens.list_active(user_id))

    # ------------------------------------------------------------------
    # Password reset
    # ------------------------------------------------------------------
    async def issue_password_reset(self, user_id: uuid.UUID) -> IssuedLink:
        """Issue a single-use password-reset link.

        Any link already outstanding for the account is spent first, so a
        mailbox holding three "reset your password" emails has exactly one that
        works — the newest. Otherwise an older link, possibly seen by whoever
        prompted the reset, would stay valid.

        Args:
            user_id: Account the link is for.

        Returns:
            The raw token and its expiry.
        """
        await self.password_resets.invalidate_outstanding(user_id)

        token = generate_token(OPAQUE_TOKEN_BYTES)
        expires_at = utc_now() + timedelta(minutes=PASSWORD_RESET_TTL_MINUTES)
        await self.password_resets.issue(user_id=user_id, raw_token=token, expires_at=expires_at)

        self.log.info("Issued a password-reset link for account {}", user_id)
        return IssuedLink(
            token=token,
            expires_at=expires_at,
            expires_in=PASSWORD_RESET_TTL_MINUTES * 60,
        )

    async def consume_password_reset(self, token: str) -> PasswordResetToken:
        """Spend a reset link, confirming it was usable.

        Args:
            token: The raw token from the link.

        Returns:
            The row that was just spent, carrying the account it belongs to.

        Raises:
            InvalidTokenError: If no such link was ever issued.
            RevokedTokenError: If it was already used or has expired.
        """
        row = await self.password_resets.get_by_token(token)
        if row is None:
            raise InvalidTokenError("This reset link is not valid.")
        if not row.is_usable:
            raise RevokedTokenError("This reset link has already been used or has expired.")

        row.consume()
        await self.session.flush()
        return row

    # ------------------------------------------------------------------
    # Email verification
    # ------------------------------------------------------------------
    async def issue_email_verification(self, *, user_id: uuid.UUID, email: str) -> IssuedLink:
        """Issue a single-use link confirming an email address.

        The address is recorded on the row: a user may change their email
        between the link being sent and followed, and confirming the *old*
        address must not mark the *new* one as verified.

        Args:
            user_id: Account the link is for.
            email: Address being confirmed, as it stands now.

        Returns:
            The raw token and its expiry.
        """
        await self.verifications.invalidate_outstanding(user_id)

        token = generate_token(OPAQUE_TOKEN_BYTES)
        expires_at = utc_now() + timedelta(hours=EMAIL_VERIFICATION_TTL_HOURS)
        await self.verifications.issue(
            user_id=user_id,
            raw_token=token,
            expires_at=expires_at,
            email=email.strip().lower(),
        )

        self.log.info("Issued an email-verification link for account {}", user_id)
        return IssuedLink(
            token=token,
            expires_at=expires_at,
            expires_in=EMAIL_VERIFICATION_TTL_HOURS * 3600,
        )

    async def consume_email_verification(self, token: str) -> EmailVerificationToken:
        """Spend a verification link, confirming it was usable.

        Args:
            token: The raw token from the link.

        Returns:
            The row that was just spent, carrying the account and the address
            it confirms.

        Raises:
            InvalidTokenError: If no such link was ever issued.
            RevokedTokenError: If it was already used or has expired.
        """
        row = await self.verifications.get_by_token(token)
        if row is None:
            raise InvalidTokenError("This verification link is not valid.")
        if not row.is_usable:
            raise RevokedTokenError("This verification link has already been used or has expired.")

        row.consume()
        await self.session.flush()
        return row

    # ------------------------------------------------------------------
    # Housekeeping
    # ------------------------------------------------------------------
    async def purge_expired(self) -> dict[str, int]:
        """Delete credentials that can no longer be used.

        Rows are kept until expiry rather than until they are spent, because a
        spent row is what makes a replay detectable. Past expiry they prove
        nothing and are only taking up space.

        Returns:
            How many rows were removed from each table.
        """
        return {
            "refresh_tokens": await self.refresh_tokens.delete_expired(),
            "password_reset_tokens": await self.password_resets.delete_expired(),
            "email_verification_tokens": await self.verifications.delete_expired(),
        }


__all__ = ["CredentialService", "IssuedLink"]
