"""Schemas for the user aggregate.

``UserCreate`` accepts a plaintext password purely as an input contract; the
hashing step and every authentication flow live in the authentication module.
Only ``UserCreateInternal`` — which carries an already-hashed password — reaches
the repository layer.

Three read shapes exist, and the difference between them is what they are
allowed to disclose:

``PublicUserResponse``
    What anyone may see about another account: handle, display name, bio,
    picture and coarse location. No email, no flags, no audit timestamps.
``UserResponse``
    The signed-in user's own profile, or an administrator's view of an account.
``UserInternal``
    Adds the password digest; never returned by an endpoint.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.common.enums import Theme, UserRole
from app.core.constants import DEFAULT_ACCENT_COLOR, DEFAULT_LANGUAGE, DEFAULT_TIMEZONE
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import (
    AccentColor,
    Bio,
    City,
    CountryCode,
    Email,
    FullName,
    HashedPassword,
    LanguageTag,
    NamePart,
    Password,
    TimezoneName,
    Username,
)


class UserBase(BaseSchema):
    """Fields shared by the user input schemas."""

    email: Email
    username: Username
    full_name: FullName | None = Field(default=None, description="Optional display name.")


class UserCreate(UserBase):
    """Payload accepted when registering a new account."""

    password: Password


class UserCreateInternal(UserBase):
    """Payload handed to the repository once the password has been hashed."""

    hashed_password: HashedPassword
    is_active: bool = Field(default=True, description="Whether the account may be used.")
    is_verified: bool = Field(
        default=False, description="Whether the email address has been confirmed."
    )
    role: UserRole = Field(default=UserRole.USER, description="Authorisation role of the account.")


class ProfileFields(BaseSchema):
    """The profile attributes a user may edit."""

    first_name: NamePart | None = Field(default=None, description="Given name.")
    last_name: NamePart | None = Field(default=None, description="Family name.")
    bio: Bio | None = Field(default=None, description="Short self-description.")
    country: CountryCode | None = Field(
        default=None, description="ISO 3166-1 alpha-2 country code."
    )
    city: City | None = Field(default=None, description="City of residence.")
    timezone: TimezoneName | None = Field(default=None, description="IANA timezone name.")
    language: LanguageTag | None = Field(default=None, description="Preferred language tag.")


class UpdateUserRequest(ProfileFields):
    """Partial profile update; omitted fields are left untouched.

    Sending an explicit ``null`` clears an optional field, which is why callers
    must combine this with ``exclude_unset`` semantics — the service only
    applies the keys actually present in the request body.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "first_name": "Mubashir",
                "last_name": "Gul",
                "bio": "Building Queryly.",
                "country": "PK",
                "city": "Karachi",
                "timezone": "Asia/Karachi",
                "language": "en",
            }
        }
    }

    username: Username | None = Field(default=None, description="New unique handle.")
    email: Email | None = Field(default=None, description="New unique email address.")

    @model_validator(mode="after")
    def _reject_empty_update(self) -> Self:
        """Reject a request that would change nothing."""
        if not self.model_fields_set:
            raise ValueError("at least one field must be supplied")
        return self


class UserUpdate(BaseSchema):
    """Repository-facing partial update, including administrative flags."""

    email: Email | None = None
    username: Username | None = None
    full_name: FullName | None = None
    first_name: NamePart | None = None
    last_name: NamePart | None = None
    bio: Bio | None = None
    country: CountryCode | None = None
    city: City | None = None
    timezone: TimezoneName | None = None
    language: LanguageTag | None = None
    is_active: bool | None = None
    is_verified: bool | None = None
    role: UserRole | None = None


class UserUpdateInternal(UserUpdate):
    """Partial update payload including columns the API never exposes."""

    hashed_password: HashedPassword | None = None
    last_login: datetime | None = None
    deleted_at: datetime | None = None


class DeleteAccountRequest(BaseSchema):
    """Payload accepted when a user closes their own account.

    The password is required so that a stolen access token alone cannot destroy
    an account, and the typed confirmation guards against accidental calls.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"password": "Str0ng!Passw0rd", "confirm": True}}
    }

    password: Password = Field(description="The account's current password.")
    confirm: bool = Field(
        default=False, description="Must be `true` to acknowledge the account will be closed."
    )
    reason: str | None = Field(
        default=None,
        max_length=500,
        description="Optional feedback about why the account is closed.",
    )

    @model_validator(mode="after")
    def _require_confirmation(self) -> Self:
        """Reject a deletion that was not explicitly confirmed."""
        if not self.confirm:
            raise ValueError("confirm must be true to close the account")
        return self


class PublicUserResponse(BaseSchema):
    """What one user may see about another.

    Deliberately omits the email address, the account flags, the audit
    timestamps and every internal identifier other than the handle.
    """

    username: str = Field(description="Public handle.")
    display_name: str = Field(description="Best available human-readable name.")
    bio: str | None = Field(default=None, description="Short self-description.")
    profile_picture_url: str | None = Field(
        default=None, description="Public URL of the profile picture."
    )
    country: str | None = Field(default=None, description="ISO 3166-1 alpha-2 country code.")
    city: str | None = Field(default=None, description="City of residence.")
    member_since: datetime = Field(description="When the account was created, in UTC.")


class UserResponse(EntitySchema):
    """A full account, returned to its owner or to an administrator."""

    email: Email
    username: Username
    full_name: str | None = Field(default=None, description="Display name from registration.")
    first_name: str | None = Field(default=None, description="Given name.")
    last_name: str | None = Field(default=None, description="Family name.")
    display_name: str = Field(description="Best available human-readable name.")
    bio: str | None = Field(default=None, description="Short self-description.")
    profile_picture_url: str | None = Field(
        default=None, description="Public URL of the profile picture."
    )
    country: str | None = Field(default=None, description="ISO 3166-1 alpha-2 country code.")
    city: str | None = Field(default=None, description="City of residence.")
    timezone: str = Field(default=DEFAULT_TIMEZONE, description="IANA timezone name.")
    language: str = Field(default=DEFAULT_LANGUAGE, description="Preferred language tag.")
    theme: Theme = Field(default=Theme.SYSTEM, description="Selected colour scheme.")
    accent_color: str = Field(
        default=DEFAULT_ACCENT_COLOR, description="Selected interface accent colour."
    )
    is_active: bool = Field(description="Whether the account may be used.")
    is_verified: bool = Field(description="Whether the email address has been confirmed.")
    role: UserRole = Field(default=UserRole.USER, description="Authorisation role of the account.")
    is_superuser: bool = Field(
        description="Whether the account holds platform-wide privileges. Derived from `role`."
    )
    onboarding_completed: bool = Field(
        default=False, description="Whether the first-run onboarding flow has been finished."
    )
    last_login: datetime | None = Field(
        default=None, description="Most recent successful sign-in, in UTC."
    )
    deleted_at: datetime | None = Field(
        default=None, description="Soft-deletion time in UTC, when the account is closed."
    )


class AccountInfoResponse(BaseSchema):
    """Account status and preferences, without the profile content."""

    id: UUID = Field(description="Primary identifier of the account.")
    email: Email
    username: Username
    is_active: bool = Field(description="Whether the account may be used.")
    is_verified: bool = Field(description="Whether the email address has been confirmed.")
    role: UserRole = Field(description="Authorisation role of the account.")
    is_superuser: bool = Field(
        description="Whether the account holds platform-wide privileges. Derived from `role`."
    )
    is_deleted: bool = Field(description="Whether the account has been closed.")
    onboarding_completed: bool = Field(
        description="Whether the first-run onboarding flow has been finished."
    )
    timezone: str = Field(description="IANA timezone name.")
    language: str = Field(description="Preferred language tag.")
    theme: Theme = Field(description="Selected colour scheme.")
    accent_color: str = Field(description="Selected interface accent colour.")
    has_profile_picture: bool = Field(description="Whether a profile picture is set.")
    last_login: datetime | None = Field(
        default=None, description="Most recent successful sign-in, in UTC."
    )
    created_at: datetime = Field(description="Account creation time in UTC.")
    updated_at: datetime = Field(description="Last modification time in UTC.")
    deleted_at: datetime | None = Field(default=None, description="Soft-deletion time in UTC.")


class ProfileImageResponse(BaseSchema):
    """The outcome of a profile-picture upload."""

    profile_picture_url: str = Field(description="Public URL of the stored image.")
    content_type: str = Field(description="Format the image was identified as.")
    size_bytes: int = Field(ge=0, description="Size of the stored image in bytes.")
    uploaded_at: datetime = Field(description="When the image was stored, in UTC.")


class UserInternal(UserResponse):
    """Full row representation, including the password digest.

    Never return this schema from an endpoint: it exists so that services can
    move complete user records across layer boundaries.
    """

    hashed_password: HashedPassword


class UserSummary(BaseSchema):
    """Compact user reference embedded in other payloads."""

    id: UUID = Field(description="Primary identifier of the account.")
    username: Username
    display_name: str = Field(description="Best available human-readable name.")
    profile_picture_url: str | None = Field(
        default=None, description="Public URL of the profile picture."
    )


def with_picture_url(user: Any, url: str | None) -> dict[str, Any]:
    """Return the attributes of ``user`` plus the resolved picture URL.

    The ORM stores an opaque storage key while the API exposes a URL; this
    keeps that translation in one place for every read schema.

    Args:
        user: The ORM user instance.
        url: Public URL derived from the stored key, if any.

    Returns:
        A mapping suitable for ``model_validate``.
    """
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username,
        "full_name": user.full_name,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "display_name": user.display_name,
        "bio": user.bio,
        "profile_picture_url": url,
        "country": user.country,
        "city": user.city,
        "timezone": user.timezone,
        "language": user.language,
        "theme": user.theme,
        "accent_color": user.accent_color,
        "is_active": user.is_active,
        "is_verified": user.is_verified,
        "role": user.role,
        "is_superuser": user.is_superuser,
        "onboarding_completed": user.onboarding_completed,
        "last_login": user.last_login,
        "deleted_at": user.deleted_at,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
        "member_since": user.created_at,
    }


__all__ = [
    "AccountInfoResponse",
    "DeleteAccountRequest",
    "ProfileFields",
    "ProfileImageResponse",
    "PublicUserResponse",
    "UpdateUserRequest",
    "UserBase",
    "UserCreate",
    "UserCreateInternal",
    "UserInternal",
    "UserResponse",
    "UserSummary",
    "UserUpdate",
    "UserUpdateInternal",
    "with_picture_url",
]
