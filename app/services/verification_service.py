"""One-time codes for confirming an email address.

Issue a code, mail it, accept it once, within ten minutes, at most five wrong
guesses. The code exists in plain form exactly twice — in the message, and for
the moment it is compared — and is stored only as a digest, because six digits
is a small enough keyspace that a readable column would be equivalent to
reading the user's inbox.

**Rate limiting lives here rather than in the middleware.** The generic limiter
counts requests per address and per account; this one has to count *per account
per purpose*, because the resource being protected is somebody else's inbox
rather than the server. A caller who can request a code every second can have
Queryly send a stranger a hundred emails.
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

        await self._enforce_limits(user.id, OtpPurpose.EMAIL_VERIFICATION)

        # The previous code stops working the moment a new one is issued, so a
        # mailbox holding three codes has exactly one that works.
        await self.codes.invalidate_outstanding(
            user_id=user.id, purpose=OtpPurpose.EMAIL_VERIFICATION
        )

        code = generate_code()
        await self.codes.issue(
            user_id=user.id,
            purpose=OtpPurpose.EMAIL_VERIFICATION,
            code=code,
            email=user.email,
            ttl_minutes=OTP_TTL_MINUTES,
        )
        await self._start_cooldown(user.id, OtpPurpose.EMAIL_VERIFICATION)

        # The account, never the code. A log line carrying the code would put
        # it in a file, a shipper and whatever indexes that file downstream.
        self.log.info("Issued an email-verification code for account {}", user.id)
        return IssuedCode(
            code=code,
            email=user.email,
            expires_in=OTP_TTL_MINUTES * 60,
            resend_after=OTP_RESEND_COOLDOWN_SECONDS,
        )

    # ------------------------------------------------------------------
    # Verifying
    # ------------------------------------------------------------------
    async def verify_code(self, user: User, code: str) -> OneTimeCode:
        """Check a code and spend it.

        A wrong code is counted against the issued record rather than merely
        rejected: six digits is small enough that unlimited guessing would
        eventually succeed.

        Args:
            user: Account presenting the code.
            code: What they entered.

        Returns:
            The spent record, carrying the address it confirms.

        Raises:
            BadRequestError: If no code is outstanding, or the one entered is
                wrong. Both report the same thing: to a caller who is guessing,
                "there is no code" and "that is not the code" are not worth
                distinguishing.
        """
        record = await self.codes.find_active(
            user_id=user.id, purpose=OtpPurpose.EMAIL_VERIFICATION
        )
        if record is None:
            raise BadRequestError("That code is not valid. Request a new one and try again.")

        if not secrets.compare_digest(record.code_hash, hash_value(code.strip())):
            record.record_failure()
            # **Committed, not merely flushed.** This method raises immediately
            # below, the request-scoped session rolls back on the way out, and
            # a flushed increment would go with it — leaving the attempt cap
            # counting to five and never arriving, which is the whole defence a
            # six-digit code has. The counter has to survive the error it
            # causes, so it is committed before the error is raised.
            await self.session.commit()
            remaining = max(0, OTP_MAX_ATTEMPTS - record.attempts)
            self.log.info(
                "Wrong verification code for account {} ({} attempt(s) left)", user.id, remaining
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
            ConflictError: If the address is already confirmed. Checked before
                the code is spent, so a second call cannot burn a live code —
                and so nothing downstream can be told twice that an account
                has just been verified.
            BadRequestError: If the code is wrong or expired, or the address
                has changed since the code was issued.
        """
        if user.is_verified:
            raise ConflictError("This email address is already verified.")

        record = await self.verify_code(user, code)

        if record.email != user.email.strip().lower():
            raise BadRequestError(
                "This code confirms an address that is no longer on the account. Request a new one."
            )

        await self.users.set_verified(user, verified=True)
        self.log.info("Account {} verified its email address", user.id)
        return user

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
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
