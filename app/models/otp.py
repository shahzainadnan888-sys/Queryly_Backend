"""One-time codes mailed to confirm an email address.

**Only the digest is stored.** A six-digit code has a million possibilities,
which is small enough that storing it in the clear would make a database read
equivalent to reading the user's inbox. The raw code exists once, in the
message that carries it.

That small keyspace is also why :attr:`OneTimeCode.attempts` exists: a code
that could be guessed in a million tries must be locked out long before that,
so verification is capped and the code is burnt when the cap is reached.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import OtpPurpose
from app.core.constants import (
    EMAIL_MAX_LENGTH,
    OTP_MAX_ATTEMPTS,
    TOKEN_HASH_LENGTH,
)
from app.models.base import Base, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.user import User


class OneTimeCode(Base, UUIDPrimaryKeyMixin):
    """A short numeric code, valid once and briefly."""

    __tablename__ = "one_time_codes"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account the code was issued to.",
    )
    purpose: Mapped[OtpPurpose] = mapped_column(
        enum_column(OtpPurpose, "otp_purpose"),
        nullable=False,
        index=True,
        doc="What presenting this code authorises.",
    )
    code_hash: Mapped[str] = mapped_column(
        String(TOKEN_HASH_LENGTH),
        nullable=False,
        index=True,
        doc="SHA-256 digest of the code; never the code itself.",
    )
    email: Mapped[str] = mapped_column(
        String(EMAIL_MAX_LENGTH),
        nullable=False,
        doc=(
            "Address this code confirms, as it stood when the code was "
            "issued. A user may change their email between the code being "
            "sent and entered, and confirming the old address must not verify "
            "the new one."
        ),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
        doc="When the code stops being accepted, in UTC.",
    )
    consumed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the code has already been used.",
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When it was used, in UTC.",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Failed verification attempts against this code.",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        doc="Issue time, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="one_time_codes", lazy="raise")

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        Index("ix_one_time_codes_user_purpose_consumed", "user_id", "purpose", "consumed"),
        Index("ix_one_time_codes_expires_consumed", "expires_at", "consumed"),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def is_expired(self) -> bool:
        """Whether the code has passed its expiry."""
        return self.expires_at <= utc_now()

    @property
    def is_exhausted(self) -> bool:
        """Whether too many wrong codes have been tried against this one."""
        return self.attempts >= OTP_MAX_ATTEMPTS

    @property
    def is_usable(self) -> bool:
        """Whether the code may still be presented."""
        return not self.consumed and not self.is_expired and not self.is_exhausted

    def record_failure(self) -> None:
        """Count a wrong code, burning the record once the cap is reached.

        Burning it matters: six digits is a small keyspace, and an attacker who
        may keep guessing forever will eventually be right.
        """
        self.attempts += 1
        if self.attempts >= OTP_MAX_ATTEMPTS:
            self.consumed = True
            self.consumed_at = utc_now()

    def consume(self) -> None:
        """Spend the code so it cannot be presented twice."""
        self.consumed = True
        self.consumed_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation that never discloses the digest."""
        return f"<OneTimeCode purpose={self.purpose.value!r} user_id={self.user_id!r}>"


__all__ = ["OneTimeCode"]
