"""One-time codes for confirming an address, and for changing one.

Two flows share this service because they share every rule: issue a code, mail
it, accept it once, within ten minutes, at most five wrong guesses. Only what
happens on success differs — one marks the account verified, the other swaps
the address over.

**Rate limiting lives here rather than in the middleware.** The generic limiter
counts requests per address and per account; this one has to count *per
account per purpose*, because the resource being protected is somebody else's
inbox rather than the server. A caller who can request a code every second can
have Queryly send a stranger a hundred emails.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.common.enums import OtpPurpose
from app.core.config import Settings
from app.core.constants import (
    OTP_HOURLY_LIMIT,
    OTP_LENGTH,
    OTP_MAX_ATTEMPTS,
    OTP_RATE_NAMESPACE,
    OTP_RESEND_COOLDOWN_SECONDS,
    OTP_TTL_MINUTES,
)
from app.core.exceptions import (
    BadRequestError,
    ConflictError,
    TooManyRequestsError,
    UserAlreadyExistsError,
)
from app.core.security import hash_value
from app.models.otp import OneTimeCode
from app.models.user import User
from app.repositories.email_repository import OneTimeCodeRepository
from app.repositories.user_repository import UserRepository
from app.services.base import BaseService
from app.utils.datetime_utils import utc_now


@dataclass(frozen=True, slots=True)
class IssuedCode:
    """A freshly minted code and what a client may be told about it.

    Attributes:
        code: The plain code. Goes into the message and **nowhere else** — not
            the log, not the API response, not the database.
        email: Address it was sent to.
        expires_in: Seconds until it stops working.
        resend_after: Seconds a caller must wait before asking for another.
    """

    code: str
    email: str
    expires_in: int
    resend_after: int


class VerificationService(BaseService):
    """Issues and verifies the codes that confirm an email address."""

    def __init__(
        self,
        *,
        codes: OneTimeCodeRepository,
        users: UserRepository,
        cache: Redis | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the code store, the account repository and the cache.

        Args:
            codes: Repository over issued codes.
            users: Repository over accounts.
            cache: Redis client backing the resend cooldown. Optional: without
                it the hourly cap still applies, since that is counted in the
                database, but the per-minute cooldown cannot be enforced.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=codes.session, cache=cache, config=config)
        self.codes = codes
        self.users = users

    # ------------------------------------------------------------------
    # Issuing
    # ------------------------------------------------------------------
    async def issue_verification_code(self, user: User) -> IssuedCode:
        """Issue a code confirming the account's current address.

        Args:
            user: Account to verify.

        Returns:
            The code and its lifetime.

        Raises:
            ConflictError: If the address is already confirmed.
            TooManyRequestsError: If a code was requested too recently, or too
                many have been requested this hour.
        """
        if user.is_verified:
            raise ConflictError("This email address is already verified.")

        return await self._issue(user, purpose=OtpPurpose.EMAIL_VERIFICATION, email=user.email)

    async def issue_email_change_code(self, user: User, new_email: str) -> IssuedCode:
        """Issue a code confirming a **new** address.

        The account keeps its current address until the code is entered, so a
        typo cannot lock somebody out of their own account.

        Args:
            user: Account requesting the change.
            new_email: Address to move to.

        Returns:
            The code and its lifetime.

        Raises:
            BadRequestError: If the new address is the current one.
            UserAlreadyExistsError: If another account already uses it.
            TooManyRequestsError: If codes have been requested too often.
        """
        candidate = new_email.strip().lower()
        if candidate == user.email.strip().lower():
            raise BadRequestError("That is already the address on this account.")
        if await self.users.email_exists(candidate, exclude_id=user.id):
            raise UserAlreadyExistsError("An account with this email address already exists.")

        issued = await self._issue(user, purpose=OtpPurpose.EMAIL_CHANGE, email=candidate)
        # Recorded so the pending address survives a restart and so the
        # account page can show "waiting on confirmation".
        await self.users.update(user, pending_email=candidate)
        return issued

    # ------------------------------------------------------------------
    # Verifying
    # ------------------------------------------------------------------
    async def verify_code(self, user: User, code: str, *, purpose: OtpPurpose) -> OneTimeCode:
        """Check a code and spend it.

        A wrong code is counted against the issued record rather than merely
        rejected: six digits is small enough that unlimited guessing would
        eventually succeed.

        Args:
            user: Account presenting the code.
            code: What they entered.
            purpose: Which flow they are completing.

        Returns:
            The spent record, carrying the address it confirms.

        Raises:
            BadRequestError: If no code is outstanding, or the one entered is
                wrong. Both report the same thing: presenting a valid code and
                presenting nothing are not worth distinguishing to a caller
                who is guessing.
        """
        record = await self.codes.find_active(user_id=user.id, purpose=purpose)
        if record is None:
            raise BadRequestError("That code is not valid. Request a new one and try again.")

        if not secrets.compare_digest(record.code_hash, hash_value(code.strip())):
            record.record_failure()
            await self.session.flush()
            remaining = max(0, OTP_MAX_ATTEMPTS - record.attempts)
            self.log.info(
                "Wrong {} code for account {} ({} attempt(s) left)",
                purpose.value,
                user.id,
                remaining,
            )
            raise BadRequestError(
                "That code is not correct."
                + (f" {remaining} attempt(s) remaining." if remaining else " Request a new code."),
                details={"attempts_remaining": remaining},
            )

        record.consume()
        await self.session.flush()
        return record

    async def confirm_verification(self, user: User, code: str) -> User:
        """Complete address verification.

        Args:
            user: Account presenting the code.
            code: What they entered.

        Returns:
            The account, now verified.

        Raises:
            BadRequestError: If the code is wrong or expired, or the address
                has changed since the code was issued.
        """
        record = await self.verify_code(user, code, purpose=OtpPurpose.EMAIL_VERIFICATION)

        if record.email != user.email.strip().lower():
            raise BadRequestError(
                "This code confirms an address that is no longer on the account. Request a new one."
            )

        await self.users.set_verified(user, verified=True)
        self.log.info("Account {} verified its email address", user.id)
        return user

    async def confirm_email_change(self, user: User, code: str) -> User:
        """Complete an address change.

        Args:
            user: Account presenting the code.
            code: What they entered.

        Returns:
            The account, now on the new address.

        Raises:
            BadRequestError: If the code is wrong or expired.
            UserAlreadyExistsError: If the address was claimed by somebody else
                while the code was outstanding.
        """
        record = await self.verify_code(user, code, purpose=OtpPurpose.EMAIL_CHANGE)

        # Re-checked at the moment of the swap, not only when the code was
        # issued: ten minutes is long enough for somebody else to register it.
        if await self.users.email_exists(record.email, exclude_id=user.id):
            await self.users.update(user, pending_email=None)
            raise UserAlreadyExistsError(
                "That address was registered by someone else while this request was outstanding."
            )

        previous = user.email
        await self.users.update(
            user,
            email=record.email,
            pending_email=None,
            # The new address has just been proven; the old verification said
            # nothing about it, so the flag carries over rather than resetting.
            is_verified=True,
        )
        self.log.info("Account {} moved from one address to another", user.id)
        # Returned so a caller can notify the old address that it changed.
        user.__dict__["_previous_email"] = previous
        return user

    async def cancel_email_change(self, user: User) -> None:
        """Abandon an outstanding address change.

        Args:
            user: Account cancelling.
        """
        await self.codes.invalidate_outstanding(user_id=user.id, purpose=OtpPurpose.EMAIL_CHANGE)
        await self.users.update(user, pending_email=None)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _issue(self, user: User, *, purpose: OtpPurpose, email: str) -> IssuedCode:
        """Mint, record and rate-limit one code.

        Args:
            user: Account the code is for.
            purpose: What it authorises.
            email: Address it confirms.

        Returns:
            The issued code.

        Raises:
            TooManyRequestsError: If the cooldown or the hourly cap applies.
        """
        await self._enforce_limits(user.id, purpose)

        # The previous code stops working the moment a new one is issued, so a
        # mailbox holding three codes has exactly one that works.
        await self.codes.invalidate_outstanding(user_id=user.id, purpose=purpose)

        code = generate_code()
        await self.codes.issue(
            user_id=user.id,
            purpose=purpose,
            code=code,
            email=email,
            ttl_minutes=OTP_TTL_MINUTES,
        )
        await self._start_cooldown(user.id, purpose)

        self.log.info("Issued a {} code for account {}", purpose.value, user.id)
        return IssuedCode(
            code=code,
            email=email,
            expires_in=OTP_TTL_MINUTES * 60,
            resend_after=OTP_RESEND_COOLDOWN_SECONDS,
        )

    async def _enforce_limits(self, user_id: uuid.UUID, purpose: OtpPurpose) -> None:
        """Refuse a request that is too soon or too frequent.

        Two limits, deliberately in different places. The **cooldown** lives in
        Redis because it is a short-lived counter read on every request. The
        **hourly cap** is counted in the database, so it survives a cache flush
        — the limit that actually protects somebody's inbox must not be
        clearable by restarting Redis.

        Args:
            user_id: Account requesting a code.
            purpose: What the code would authorise.

        Raises:
            TooManyRequestsError: If either limit applies.
        """
        if self.has_cache:
            try:
                ttl = await self.cache.ttl(self._cooldown_key(user_id, purpose))
                if ttl and ttl > 0:
                    raise TooManyRequestsError(
                        f"Please wait {ttl} second(s) before requesting another code.",
                        headers={"Retry-After": str(ttl)},
                        details={"retry_after_seconds": ttl},
                    )
            except (RedisError, OSError):
                # Fail open on the cooldown: the hourly cap below is the real
                # protection, and a cache outage must not block verification.
                self.log.debug("Cooldown unavailable; relying on the hourly cap")

        issued = await self.codes.issued_since(
            user_id=user_id, purpose=purpose, since=utc_now() - timedelta(hours=1)
        )
        if issued >= OTP_HOURLY_LIMIT:
            raise TooManyRequestsError(
                "Too many verification codes requested. Please try again later.",
                details={"limit": OTP_HOURLY_LIMIT, "window": "1 hour"},
            )

    async def _start_cooldown(self, user_id: uuid.UUID, purpose: OtpPurpose) -> None:
        """Begin the per-request cooldown, ignoring a cache failure."""
        if not self.has_cache:
            return
        try:
            await self.cache.set(
                self._cooldown_key(user_id, purpose),
                "1",
                ex=OTP_RESEND_COOLDOWN_SECONDS,
            )
        except (RedisError, OSError):
            self.log.debug("Could not start the resend cooldown for account {}", user_id)

    def _cooldown_key(self, user_id: uuid.UUID, purpose: OtpPurpose) -> str:
        """Return the cache key holding one account's cooldown."""
        return f"{self.settings.REDIS_KEY_PREFIX}:{OTP_RATE_NAMESPACE}:{purpose.value}:{user_id}"


def generate_code(length: int = OTP_LENGTH) -> str:
    """Return a numeric code drawn from a cryptographic source.

    ``secrets`` rather than ``random``: the latter is seeded predictably and a
    predictable verification code is not a verification code.

    Args:
        length: How many digits.

    Returns:
        A zero-padded numeric string, e.g. ``"048213"``. Padding matters —
        trimming a leading zero would make one code in ten a digit short.
    """
    ceiling = 10**length
    return str(secrets.randbelow(ceiling)).zfill(length)


__all__ = ["IssuedCode", "VerificationService", "generate_code"]
