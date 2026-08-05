"""Durable records of the long-lived credentials issued to an account.

Three credentials outlive a single request and therefore need server-side
state: the refresh token that mints new access tokens, the link mailed to reset
a forgotten password, and the link mailed to confirm an address.

**Only digests are stored.** Every table here holds a SHA-256 digest of the
credential rather than the credential itself, so a database leak cannot be
replayed against the API — the same reason a password is never stored in the
clear. The raw value exists once, in the response or the email that carries it.

These tables are the system of record. Redis still fronts the *access*-token
deny-list, where a short lifetime makes a cache miss harmless; a refresh token
lives for weeks, so its revocation state has to survive a cache flush.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from app.core.constants import TOKEN_HASH_LENGTH, USER_AGENT_MAX_LENGTH
from app.models.base import Base, UUIDPrimaryKeyMixin
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.user import User


class _IssuedTokenMixin:
    """Columns shared by every credential issued against an account.

    Declared as a mixin rather than an abstract model so each table keeps its
    own indexes and lifecycle column while the parts that must not drift —
    the owning account, the digest and the expiry — are written once.
    """

    @declared_attr
    @classmethod
    def user_id(cls) -> Mapped[uuid.UUID]:
        """Account the credential was issued to."""
        return mapped_column(
            PGUUID(as_uuid=True),
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
            doc="Account the credential belongs to.",
        )

    @declared_attr
    @classmethod
    def token_hash(cls) -> Mapped[str]:
        """SHA-256 digest of the credential; never the credential itself."""
        return mapped_column(
            String(TOKEN_HASH_LENGTH),
            nullable=False,
            unique=True,
            index=True,
            doc="SHA-256 digest of the issued credential.",
        )

    @declared_attr
    @classmethod
    def expires_at(cls) -> Mapped[datetime]:
        """When the credential stops being accepted."""
        return mapped_column(
            DateTime(timezone=True),
            nullable=False,
            index=True,
            doc="Expiry time of the credential, in UTC.",
        )

    @declared_attr
    @classmethod
    def created_at(cls) -> Mapped[datetime]:
        """When the credential was issued."""
        return mapped_column(
            DateTime(timezone=True),
            nullable=False,
            default=utc_now,
            doc="Issue time of the credential, in UTC.",
        )

    @property
    def is_expired(self) -> bool:
        """Whether the credential has passed its expiry time."""
        return self.expires_at <= utc_now()


class RefreshToken(Base, UUIDPrimaryKeyMixin, _IssuedTokenMixin):
    """A refresh token that can mint new access tokens until it is revoked.

    Refreshing *rotates*: presenting a token revokes it as the replacement pair
    is issued. A revoked token that is presented again therefore signals either
    a replayed request or a stolen credential, which is why the row survives
    revocation instead of being deleted.
    """

    __tablename__ = "refresh_tokens"

    revoked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the token has been revoked and can no longer be exchanged.",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the token was revoked, in UTC.",
    )
    user_agent: Mapped[str | None] = mapped_column(
        String(USER_AGENT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Client that requested the token, recorded to help a user recognise a session.",
    )

    user: Mapped[User] = relationship(back_populates="refresh_tokens", lazy="raise")

    __table_args__ = (
        # Answers "which sessions are live for this account", which is both the
        # revoke-everything sweep after a password change and the session list.
        Index("ix_refresh_tokens_user_revoked", "user_id", "revoked"),
        # Lets the expiry sweep find dead rows without scanning the table.
        Index("ix_refresh_tokens_expires_revoked", "expires_at", "revoked"),
    )

    @property
    def is_usable(self) -> bool:
        """Whether the token may still be exchanged for a new pair."""
        return not self.revoked and not self.is_expired

    def revoke(self) -> None:
        """Mark the token as spent, keeping the row as an audit trail."""
        if self.revoked:
            return
        self.revoked = True
        self.revoked_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation that never discloses the digest."""
        return f"<RefreshToken id={self.id!r} user_id={self.user_id!r} revoked={self.revoked!r}>"


class PasswordResetToken(Base, UUIDPrimaryKeyMixin, _IssuedTokenMixin):
    """A single-use credential authorising a password reset.

    ``used`` is set rather than the row deleted so that a link cannot be
    replayed and so that support can see a reset happened.
    """

    __tablename__ = "password_reset_tokens"

    used: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the token has already completed a reset.",
    )
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the reset was completed, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="password_reset_tokens", lazy="raise")

    __table_args__ = (Index("ix_password_reset_tokens_user_used", "user_id", "used"),)

    @property
    def is_usable(self) -> bool:
        """Whether the token may still complete a reset."""
        return not self.used and not self.is_expired

    def consume(self) -> None:
        """Spend the token so it cannot complete a second reset."""
        self.used = True
        self.used_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation that never discloses the digest."""
        return f"<PasswordResetToken id={self.id!r} user_id={self.user_id!r} used={self.used!r}>"


class EmailVerificationToken(Base, UUIDPrimaryKeyMixin, _IssuedTokenMixin):
    """A single-use credential confirming ownership of an email address.

    The address is copied onto the row: a user may change their email between
    the link being sent and being followed, and confirming the *old* address
    must not mark the *new* one as verified.
    """

    __tablename__ = "email_verification_tokens"

    email: Mapped[str] = mapped_column(
        String(320),
        nullable=False,
        doc="Address this token confirms, as it stood when the token was issued.",
    )
    verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the token has already confirmed the address.",
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the address was confirmed, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="email_verification_tokens", lazy="raise")

    __table_args__ = (Index("ix_email_verification_tokens_user_verified", "user_id", "verified"),)

    @property
    def is_usable(self) -> bool:
        """Whether the token may still confirm an address."""
        return not self.verified and not self.is_expired

    def consume(self) -> None:
        """Spend the token so it cannot confirm an address twice."""
        self.verified = True
        self.verified_at = utc_now()

    def __repr__(self) -> str:
        """Return a debug representation that never discloses the digest."""
        return f"<EmailVerificationToken id={self.id!r} user_id={self.user_id!r}>"


__all__ = ["EmailVerificationToken", "PasswordResetToken", "RefreshToken"]
