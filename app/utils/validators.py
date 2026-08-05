"""Reusable validation predicates and coercion helpers.

Validators return booleans; ``ensure_*`` helpers raise
:class:`~app.core.exceptions.ValidationFailedError` so they can be used
directly inside services.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Final
from urllib.parse import urlsplit

from app.core.constants import MAX_LATITUDE, MAX_LONGITUDE, MIN_LATITUDE, MIN_LONGITUDE
from app.core.exceptions import ValidationFailedError

_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"
)
_USERNAME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,49}$")
_PHONE_RE: Final[re.Pattern[str]] = re.compile(r"^\+?[0-9]{7,15}$")
_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SAFE_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def is_valid_email(value: str) -> bool:
    """Return ``True`` when ``value`` looks like a valid email address."""
    return bool(_EMAIL_RE.match(value.strip()))


def is_valid_phone(value: str) -> bool:
    """Return ``True`` when ``value`` is a plausible E.164-style phone number."""
    compact = re.sub(r"[\s()-]", "", value.strip())
    return bool(_PHONE_RE.match(compact))


def is_valid_url(value: str, *, schemes: tuple[str, ...] = ("http", "https")) -> bool:
    """Return ``True`` when ``value`` is an absolute URL with an allowed scheme.

    Args:
        value: Candidate URL.
        schemes: Accepted URL schemes.

    Returns:
        Whether the URL is well-formed and allowed.
    """
    parts = urlsplit(value.strip())
    return parts.scheme.lower() in schemes and bool(parts.netloc)


def is_valid_username(value: str) -> bool:
    """Return ``True`` when ``value`` is a well-formed public handle.

    Handles are 3-50 characters long, start with a letter or digit and may
    contain dots, dashes and underscores.
    """
    return bool(_USERNAME_RE.match(value.strip()))


def is_valid_uuid(value: str | uuid.UUID) -> bool:
    """Return ``True`` when ``value`` is, or parses as, a UUID."""
    if isinstance(value, uuid.UUID):
        return True
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def has_valid_length(value: str, *, minimum: int = 0, maximum: int | None = None) -> bool:
    """Return whether ``value`` has an acceptable length.

    Args:
        value: Value to measure.
        minimum: Minimum number of characters, inclusive.
        maximum: Maximum number of characters, inclusive. ``None`` means no
            upper bound.

    Returns:
        Whether the length falls within the bounds.
    """
    length = len(value)
    return length >= minimum and (maximum is None or length <= maximum)


def is_valid_slug(value: str) -> bool:
    """Return ``True`` when ``value`` is a lower-case hyphenated slug."""
    return bool(_SLUG_RE.match(value))


def is_safe_identifier(value: str) -> bool:
    """Return ``True`` when ``value`` is a safe SQL/Python style identifier.

    Useful for validating dynamic sort columns before they reach a query.
    """
    return bool(_SAFE_IDENTIFIER_RE.match(value))


def is_valid_latitude(value: float) -> bool:
    """Return ``True`` when ``value`` is a latitude within ``[-90, 90]``."""
    return MIN_LATITUDE <= value <= MAX_LATITUDE


def is_valid_longitude(value: float) -> bool:
    """Return ``True`` when ``value`` is a longitude within ``[-180, 180]``."""
    return MIN_LONGITUDE <= value <= MAX_LONGITUDE


def is_valid_coordinates(latitude: float, longitude: float) -> bool:
    """Return ``True`` when both coordinates fall inside valid ranges."""
    return is_valid_latitude(latitude) and is_valid_longitude(longitude)


def is_blank(value: str | None) -> bool:
    """Return ``True`` when ``value`` is ``None`` or whitespace only."""
    return value is None or not value.strip()


def ensure(condition: bool, message: str, *, field: str | None = None) -> None:
    """Raise a validation error when ``condition`` is false.

    Args:
        condition: Predicate result that must hold.
        message: Message reported to the caller.
        field: Optional field name attached to the error details.

    Raises:
        ValidationFailedError: If ``condition`` is false.
    """
    if not condition:
        details: Any = (
            [{"field": field, "message": message, "type": "value_error"}] if field else None
        )
        raise ValidationFailedError(message, details=details)


def ensure_not_blank(value: str | None, field: str) -> str:
    """Return a non-blank, stripped ``value`` or raise.

    Args:
        value: Candidate value.
        field: Field name used in the error details.

    Returns:
        The stripped value.

    Raises:
        ValidationFailedError: If the value is blank.
    """
    ensure(not is_blank(value), f"'{field}' must not be empty.", field=field)
    return str(value).strip()


def ensure_in_range(value: float, *, minimum: float, maximum: float, field: str) -> float:
    """Return ``value`` when it lies within the inclusive range, else raise.

    Args:
        value: Candidate value.
        minimum: Lower inclusive bound.
        maximum: Upper inclusive bound.
        field: Field name used in the error details.

    Returns:
        The validated value.

    Raises:
        ValidationFailedError: If the value falls outside the range.
    """
    ensure(
        minimum <= value <= maximum,
        f"'{field}' must be between {minimum} and {maximum}.",
        field=field,
    )
    return value


def ensure_uuid(value: str | uuid.UUID, field: str = "id") -> uuid.UUID:
    """Return ``value`` coerced to a :class:`uuid.UUID`, or raise.

    Args:
        value: Candidate identifier.
        field: Field name used in the error details.

    Returns:
        The parsed UUID.

    Raises:
        ValidationFailedError: If the value is not a valid UUID.
    """
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValidationFailedError(
            f"'{field}' must be a valid UUID.",
            details=[{"field": field, "message": "Invalid UUID.", "type": "uuid_parsing"}],
        ) from exc


def ensure_length(value: str, *, field: str, minimum: int = 0, maximum: int | None = None) -> str:
    """Return ``value`` when its length is acceptable, else raise.

    Args:
        value: Value to measure.
        field: Field name used in the error details.
        minimum: Minimum number of characters, inclusive.
        maximum: Maximum number of characters, inclusive.

    Returns:
        The unchanged value.

    Raises:
        ValidationFailedError: If the length falls outside the bounds.
    """
    bound = f"at least {minimum}" if maximum is None else f"between {minimum} and {maximum}"
    ensure(
        has_valid_length(value, minimum=minimum, maximum=maximum),
        f"'{field}' must be {bound} characters long.",
        field=field,
    )
    return value


def ensure_valid_email(value: str, field: str = "email") -> str:
    """Return a normalised email address, or raise.

    Args:
        value: Candidate address.
        field: Field name used in the error details.

    Returns:
        The lower-cased, stripped address.

    Raises:
        ValidationFailedError: If the address is malformed.
    """
    normalised = value.strip().lower()
    ensure(is_valid_email(normalised), f"'{field}' must be a valid email address.", field=field)
    return normalised


def ensure_valid_username(value: str, field: str = "username") -> str:
    """Return a validated username, or raise.

    Args:
        value: Candidate handle.
        field: Field name used in the error details.

    Returns:
        The stripped handle.

    Raises:
        ValidationFailedError: If the handle is malformed.
    """
    normalised = value.strip()
    ensure(
        is_valid_username(normalised),
        f"'{field}' must be 3-50 characters long and may contain letters, digits, "
        "dots, dashes and underscores.",
        field=field,
    )
    return normalised


__all__ = [
    "ensure",
    "ensure_in_range",
    "ensure_length",
    "ensure_not_blank",
    "ensure_uuid",
    "ensure_valid_email",
    "ensure_valid_username",
    "has_valid_length",
    "is_blank",
    "is_safe_identifier",
    "is_valid_coordinates",
    "is_valid_email",
    "is_valid_latitude",
    "is_valid_longitude",
    "is_valid_phone",
    "is_valid_slug",
    "is_valid_url",
    "is_valid_username",
    "is_valid_uuid",
]
