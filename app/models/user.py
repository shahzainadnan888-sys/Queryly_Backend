"""User account model."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import (
    BIO_MAX_LENGTH,
    CITY_MAX_LENGTH,
    COUNTRY_MAX_LENGTH,
    DEFAULT_LANGUAGE,
    DEFAULT_TIMEZONE,
    EMAIL_MAX_LENGTH,
    FULL_NAME_MAX_LENGTH,
    LANGUAGE_MAX_LENGTH,
    NAME_PART_MAX_LENGTH,
    PASSWORD_HASH_LENGTH,
    PROFILE_PICTURE_KEY_MAX_LENGTH,
    TIMEZONE_MAX_LENGTH,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import COORDINATE_TYPE
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.conversation import Conversation
    from app.models.favorite import Favorite
    from app.models.search_history import SearchHistory


class User(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A registered Queryly account.

    Deleting a user cascades to every artefact they own — conversations (and
    through them, messages), search history and favourites — both in the
    database and in the ORM unit of work.
    """

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(
        String(EMAIL_MAX_LENGTH),
        nullable=False,
        unique=True,
        index=True,
        doc="Normalised (lower-cased) email address.",
    )
    username: Mapped[str] = mapped_column(
        String(USERNAME_MAX_LENGTH),
        nullable=False,
        unique=True,
        index=True,
        doc="Unique public handle.",
    )
    hashed_password: Mapped[str] = mapped_column(
        String(PASSWORD_HASH_LENGTH),
        nullable=False,
        doc="Password digest; never a plaintext password.",
    )
    full_name: Mapped[str | None] = mapped_column(
        String(FULL_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Display name captured at registration.",
    )
    first_name: Mapped[str | None] = mapped_column(
        String(NAME_PART_MAX_LENGTH), nullable=True, default=None, doc="Given name."
    )
    last_name: Mapped[str | None] = mapped_column(
        String(NAME_PART_MAX_LENGTH), nullable=True, default=None, doc="Family name."
    )
    bio: Mapped[str | None] = mapped_column(
        String(BIO_MAX_LENGTH), nullable=True, default=None, doc="Short self-description."
    )
    profile_picture: Mapped[str | None] = mapped_column(
        String(PROFILE_PICTURE_KEY_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Storage key of the profile picture; the public URL is derived from it.",
    )
    country: Mapped[str | None] = mapped_column(
        String(COUNTRY_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="ISO 3166-1 alpha-2 country code.",
    )
    city: Mapped[str | None] = mapped_column(
        String(CITY_MAX_LENGTH), nullable=True, default=None, doc="City of residence."
    )
    timezone: Mapped[str] = mapped_column(
        String(TIMEZONE_MAX_LENGTH),
        nullable=False,
        default=DEFAULT_TIMEZONE,
        server_default=DEFAULT_TIMEZONE,
        doc="IANA timezone name used to localise timestamps.",
    )
    language: Mapped[str] = mapped_column(
        String(LANGUAGE_MAX_LENGTH),
        nullable=False,
        default=DEFAULT_LANGUAGE,
        server_default=DEFAULT_LANGUAGE,
        doc="Preferred BCP 47 language tag.",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        doc="Whether the account may be used.",
    )
    is_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the email address has been confirmed.",
    )
    is_superuser: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the account holds platform-wide privileges.",
    )
    last_login: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="Time of the most recent successful sign-in, in UTC.",
    )
    last_latitude: Mapped[Decimal | None] = mapped_column(
        COORDINATE_TYPE,
        nullable=True,
        default=None,
        doc="Latitude the user was last known to be at.",
    )
    last_longitude: Mapped[Decimal | None] = mapped_column(
        COORDINATE_TYPE,
        nullable=True,
        default=None,
        doc="Longitude the user was last known to be at.",
    )
    last_location_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the location was last recorded, in UTC.",
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        index=True,
        doc="Soft-deletion time in UTC; ``NULL`` while the account exists.",
    )

    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )
    search_history: Mapped[list[SearchHistory]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )
    favorites: Mapped[list[Favorite]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )

    __table_args__ = (
        CheckConstraint("position('@' in email) > 1", name="email_format"),
        CheckConstraint(f"char_length(username) >= {USERNAME_MIN_LENGTH}", name="username_length"),
        Index("ix_users_created_at", "created_at"),
        Index("ix_users_is_active_created_at", "is_active", "created_at"),
        Index("ix_users_country_city", "country", "city"),
        CheckConstraint(
            "last_latitude IS NULL OR (last_latitude >= -90 AND last_latitude <= 90)",
            name="last_latitude_range",
        ),
        CheckConstraint(
            "last_longitude IS NULL OR (last_longitude >= -180 AND last_longitude <= 180)",
            name="last_longitude_range",
        ),
        CheckConstraint(
            "(last_latitude IS NULL) = (last_longitude IS NULL)",
            name="last_location_paired",
        ),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def has_location(self) -> bool:
        """Whether coordinates are on file for this account."""
        return self.last_latitude is not None and self.last_longitude is not None

    @property
    def is_deleted(self) -> bool:
        """Whether the account has been soft-deleted."""
        return self.deleted_at is not None

    @property
    def display_name(self) -> str:
        """Return the best available human-readable name.

        Prefers the structured profile name, falls back to the name captured at
        registration, and finally to the handle, which always exists.
        """
        parts = [part for part in (self.first_name, self.last_name) if part]
        if parts:
            return " ".join(parts)
        return self.full_name or self.username

    def mark_deleted(self) -> None:
        """Soft-delete the account: deactivate it and stamp the deletion time.

        The row is never removed, so the artefacts referencing it — and the
        audit trail — stay intact.
        """
        self.is_active = False
        self.deleted_at = utc_now()

    def restore(self) -> None:
        """Undo a soft delete and re-enable the account."""
        self.is_active = True
        self.deleted_at = None

    def __repr__(self) -> str:
        """Return a debug representation without exposing the password hash."""
        return f"<User id={self.id!r} username={self.username!r}>"


__all__ = ["User"]
