"""Reusable annotated field types shared by the schemas.

Declaring the constraints once — length, ranges, patterns and normalisation —
keeps every create/update/response schema consistent with the columns declared
in :mod:`app.models`.
"""

from __future__ import annotations

from typing import Annotated, Any, Final
from zoneinfo import available_timezones

from pydantic import (
    AfterValidator,
    BeforeValidator,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
)

from app.core.constants import (
    ACCENT_COLOR_MAX_LENGTH,
    ADDRESS_MAX_LENGTH,
    BIO_MAX_LENGTH,
    BUSINESS_QUERY_MAX_LENGTH,
    CACHE_KEY_LENGTH,
    CITY_MAX_LENGTH,
    CONVERSATION_TITLE_MAX_LENGTH,
    EMAIL_MAX_LENGTH,
    EXTERNAL_ID_MAX_LENGTH,
    FAVORITE_TITLE_MAX_LENGTH,
    FULL_NAME_MAX_LENGTH,
    LANGUAGE_MAX_LENGTH,
    MAX_LATITUDE,
    MAX_LONGITUDE,
    MIN_LATITUDE,
    MIN_LONGITUDE,
    NAME_PART_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PROVIDER_MAX_LENGTH,
    SEARCH_QUERY_MAX_LENGTH,
    SUPPORTED_ACCENT_COLORS,
    TIMEZONE_MAX_LENGTH,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
)

#: Handles accept letters, digits and separators, and must start with a letter
#: or digit so they never collide with reserved routing prefixes.
USERNAME_PATTERN: Final[str] = r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$"


def _strip_lower(value: Any) -> Any:
    """Lower-case and strip a string, leaving other values untouched."""
    return value.strip().lower() if isinstance(value, str) else value


def _collapse_whitespace(value: Any) -> Any:
    """Collapse runs of whitespace in a string, leaving other values untouched."""
    return " ".join(value.split()) if isinstance(value, str) else value


def _strip(value: Any) -> Any:
    """Trim surrounding whitespace, leaving other values untouched."""
    return value.strip() if isinstance(value, str) else value


def _known_timezone(value: str) -> str:
    """Return ``value`` when it names a timezone the system knows.

    Args:
        value: Candidate IANA timezone name.

    Returns:
        The unchanged name.

    Raises:
        ValueError: If the name is not in the IANA database.
    """
    if value not in available_timezones():
        raise ValueError("value is not a known IANA timezone name")
    return value


def _reject_blank(value: str) -> str:
    """Reject a string that is empty once stripped.

    Args:
        value: Candidate value.

    Returns:
        The unchanged value.

    Raises:
        ValueError: If the value contains no non-whitespace characters.
    """
    if not value.strip():
        raise ValueError("value must not be blank")
    return value


# ----------------------------------------------------------------------
# Identity
# ----------------------------------------------------------------------
Email = Annotated[
    EmailStr,
    BeforeValidator(_strip_lower),
    Field(max_length=EMAIL_MAX_LENGTH, description="Email address, stored lower-cased."),
]
"""A validated, normalised email address."""

Username = Annotated[
    str,
    BeforeValidator(lambda value: value.strip() if isinstance(value, str) else value),
    StringConstraints(
        min_length=USERNAME_MIN_LENGTH,
        max_length=USERNAME_MAX_LENGTH,
        pattern=USERNAME_PATTERN,
    ),
    Field(description="Unique handle: letters, digits, dot, dash and underscore."),
]
"""A validated public handle."""

Password = Annotated[
    SecretStr,
    Field(
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
        description="Plaintext password; hashed before storage.",
    ),
]
"""A plaintext password, never logged or serialised in clear text."""

FullName = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    StringConstraints(min_length=1, max_length=FULL_NAME_MAX_LENGTH),
    Field(description="Display name."),
]
"""An optional human-readable display name."""

HashedPassword = Annotated[
    str,
    Field(max_length=255, description="Password digest; never returned by the API."),
]
"""A stored password digest, used only by internal schemas."""

NamePart = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    StringConstraints(min_length=1, max_length=NAME_PART_MAX_LENGTH),
    Field(description="A given or family name."),
]
"""One half of a structured personal name."""


# ----------------------------------------------------------------------
# Profile
# ----------------------------------------------------------------------
Bio = Annotated[
    str,
    BeforeValidator(_strip),
    StringConstraints(max_length=BIO_MAX_LENGTH),
    Field(description="Short self-description."),
]
"""A profile biography."""

CountryCode = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().upper() if isinstance(value, str) else value),
    StringConstraints(pattern=r"^[A-Z]{2}$"),
    Field(description="ISO 3166-1 alpha-2 country code, e.g. `PK`."),
]
"""An ISO 3166-1 alpha-2 country code."""

City = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    StringConstraints(min_length=1, max_length=CITY_MAX_LENGTH),
    Field(description="City of residence."),
]
"""A city name."""

TimezoneName = Annotated[
    str,
    BeforeValidator(_strip),
    AfterValidator(_known_timezone),
    StringConstraints(min_length=1, max_length=TIMEZONE_MAX_LENGTH),
    Field(description="IANA timezone name, e.g. `Asia/Karachi`."),
]
"""An IANA timezone name, validated against the system database."""

LanguageTag = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
    StringConstraints(pattern=r"^[a-z]{2}(-[a-z0-9]{2,8})?$", max_length=LANGUAGE_MAX_LENGTH),
    Field(description="BCP 47 language tag, e.g. `en` or `en-gb`."),
]
"""A BCP 47 language tag."""


def _known_accent(value: str) -> str:
    """Reject an accent the interface does not ship a palette for.

    Args:
        value: Accent identifier supplied by the caller.

    Returns:
        The accent, unchanged.

    Raises:
        ValueError: If the accent is not one of the supported palettes.
    """
    if value not in SUPPORTED_ACCENT_COLORS:
        supported = ", ".join(SUPPORTED_ACCENT_COLORS)
        raise ValueError(f"unsupported accent colour; choose one of: {supported}")
    return value


AccentColor = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().lower() if isinstance(value, str) else value),
    AfterValidator(_known_accent),
    StringConstraints(min_length=1, max_length=ACCENT_COLOR_MAX_LENGTH),
    Field(description="Interface accent colour, e.g. `indigo`."),
]
"""One of the accent palettes the interface ships with."""


# ----------------------------------------------------------------------
# Text
# ----------------------------------------------------------------------
ConversationTitle = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    AfterValidator(_reject_blank),
    StringConstraints(min_length=1, max_length=CONVERSATION_TITLE_MAX_LENGTH),
    Field(description="Conversation title."),
]
"""A conversation title."""

MessageContent = Annotated[
    str,
    AfterValidator(_reject_blank),
    Field(min_length=1, description="Message body."),
]
"""A chat message body."""

SearchQuery = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    AfterValidator(_reject_blank),
    StringConstraints(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH),
    Field(description="Search query text."),
]
"""A search query as typed by the user."""

BusinessQuery = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    AfterValidator(_reject_blank),
    StringConstraints(min_length=1, max_length=BUSINESS_QUERY_MAX_LENGTH),
    Field(description="Business search query text."),
]
"""A business-search query."""

FavoriteTitle = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    AfterValidator(_reject_blank),
    StringConstraints(min_length=1, max_length=FAVORITE_TITLE_MAX_LENGTH),
    Field(description="Display title of the bookmarked entity."),
]
"""A bookmark title."""

ExternalId = Annotated[
    str,
    BeforeValidator(lambda value: value.strip() if isinstance(value, str) else value),
    StringConstraints(min_length=1, max_length=EXTERNAL_ID_MAX_LENGTH),
    Field(description="Identifier of the entity in the upstream provider."),
]
"""An upstream provider identifier."""

Address = Annotated[
    str,
    BeforeValidator(_collapse_whitespace),
    AfterValidator(_reject_blank),
    StringConstraints(min_length=1, max_length=ADDRESS_MAX_LENGTH),
    Field(description="Postal or free-form address."),
]
"""A geocodable address."""

Provider = Annotated[
    str,
    BeforeValidator(_strip_lower),
    StringConstraints(min_length=1, max_length=PROVIDER_MAX_LENGTH),
    Field(description="Upstream provider identifier."),
]
"""The name of an upstream provider."""

CacheKey = Annotated[
    str,
    StringConstraints(min_length=CACHE_KEY_LENGTH, max_length=CACHE_KEY_LENGTH),
    Field(description="SHA-256 digest identifying a cached lookup."),
]
"""A cache key digest."""


# ----------------------------------------------------------------------
# Numbers
# ----------------------------------------------------------------------
Latitude = Annotated[
    float,
    Field(ge=MIN_LATITUDE, le=MAX_LATITUDE, description="Latitude in decimal degrees."),
]
"""A latitude in decimal degrees."""

Longitude = Annotated[
    float,
    Field(ge=MIN_LONGITUDE, le=MAX_LONGITUDE, description="Longitude in decimal degrees."),
]
"""A longitude in decimal degrees."""

TokenCount = Annotated[
    int,
    Field(ge=0, description="Number of model tokens attributed to the message."),
]
"""A non-negative token count."""

ResultCount = Annotated[
    int,
    Field(ge=0, description="Number of results contained in a cached payload."),
]
"""A non-negative result count."""

TTLSeconds = Annotated[
    int,
    Field(gt=0, le=365 * 24 * 3600, description="Lifetime of a cache entry in seconds."),
]
"""A cache lifetime in seconds."""


__all__ = [
    "CACHE_KEY_LENGTH",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "PROVIDER_MAX_LENGTH",
    "USERNAME_PATTERN",
    "AccentColor",
    "Address",
    "Bio",
    "BusinessQuery",
    "CacheKey",
    "City",
    "ConversationTitle",
    "CountryCode",
    "Email",
    "ExternalId",
    "FavoriteTitle",
    "FullName",
    "HashedPassword",
    "LanguageTag",
    "Latitude",
    "Longitude",
    "MessageContent",
    "NamePart",
    "Password",
    "Provider",
    "ResultCount",
    "SearchQuery",
    "TTLSeconds",
    "TimezoneName",
    "TokenCount",
    "Username",
]
