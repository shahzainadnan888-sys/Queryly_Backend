"""String manipulation helpers used across the application."""

from __future__ import annotations

import re
import unicodedata
from typing import Final

_SLUG_INVALID_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_CAMEL_BOUNDARY_RE: Final[re.Pattern[str]] = re.compile(r"(?<!^)(?=[A-Z])")
_SNAKE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[_\s-]+")
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
_CONTROL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

DEFAULT_ELLIPSIS: Final[str] = "…"


def slugify(value: str, *, separator: str = "-", max_length: int | None = None) -> str:
    """Convert text into a lower-case, URL-safe slug.

    Args:
        value: Text to convert.
        separator: Character inserted between word groups.
        max_length: Optional maximum slug length.

    Returns:
        The generated slug, possibly empty for input without alphanumerics.
    """
    normalised = unicodedata.normalize("NFKD", value)
    ascii_only = normalised.encode("ascii", "ignore").decode("ascii").lower()
    slug = _SLUG_INVALID_RE.sub(separator, ascii_only).strip(separator)
    if max_length is not None and len(slug) > max_length:
        slug = slug[:max_length].rstrip(separator)
    return slug


def to_snake_case(value: str) -> str:
    """Convert ``camelCase`` or ``PascalCase`` text to ``snake_case``."""
    spaced = _SNAKE_SPLIT_RE.sub("_", value.strip())
    return _CAMEL_BOUNDARY_RE.sub("_", spaced).lower().replace("__", "_")


def to_camel_case(value: str) -> str:
    """Convert ``snake_case`` text to ``camelCase``."""
    head, *tail = [part for part in _SNAKE_SPLIT_RE.split(value.strip()) if part]
    if not head:
        return ""
    return head.lower() + "".join(part.capitalize() for part in tail)


def to_pascal_case(value: str) -> str:
    """Convert ``snake_case`` text to ``PascalCase``."""
    parts = [part for part in _SNAKE_SPLIT_RE.split(value.strip()) if part]
    return "".join(part.capitalize() for part in parts)


def truncate(value: str, max_length: int, *, suffix: str = DEFAULT_ELLIPSIS) -> str:
    """Shorten text to ``max_length`` characters, appending ``suffix``.

    Args:
        value: Text to shorten.
        max_length: Maximum length of the result, suffix included.
        suffix: Marker appended when truncation occurs.

    Returns:
        The truncated text.

    Raises:
        ValueError: If ``max_length`` is not positive.
    """
    if max_length <= 0:
        raise ValueError("max_length must be a positive integer.")
    if len(value) <= max_length:
        return value
    if max_length <= len(suffix):
        return value[:max_length]
    return value[: max_length - len(suffix)].rstrip() + suffix


def normalize_whitespace(value: str) -> str:
    """Collapse consecutive whitespace and trim the result."""
    return _WHITESPACE_RE.sub(" ", value).strip()


def strip_control_characters(value: str) -> str:
    """Remove non-printable control characters from text."""
    return _CONTROL_CHARS_RE.sub("", value)


def sanitize(value: str, *, max_length: int | None = None) -> str:
    """Normalise untrusted free-text input.

    Strips control characters, collapses whitespace and optionally truncates.

    Args:
        value: Raw input text.
        max_length: Optional maximum length of the result.

    Returns:
        The sanitised text.
    """
    cleaned = normalize_whitespace(strip_control_characters(value))
    return truncate(cleaned, max_length) if max_length else cleaned


def mask_email(email: str) -> str:
    """Partially mask an email address for safe display or logging.

    Args:
        email: Address to mask.

    Returns:
        The masked address, e.g. ``jo***@example.com``.
    """
    local, separator, domain = email.partition("@")
    if not separator:
        return "***"
    visible = local[:2] if len(local) > 2 else local[:1]
    return f"{visible}***@{domain}"


def pluralize(count: int, singular: str, plural: str | None = None) -> str:
    """Return ``singular`` or ``plural`` depending on ``count``.

    Args:
        count: Number of items.
        singular: Singular noun form.
        plural: Plural form; defaults to ``singular`` plus ``"s"``.

    Returns:
        The appropriate noun form.
    """
    return singular if abs(count) == 1 else (plural or f"{singular}s")


__all__ = [
    "mask_email",
    "normalize_whitespace",
    "pluralize",
    "sanitize",
    "slugify",
    "strip_control_characters",
    "to_camel_case",
    "to_pascal_case",
    "to_snake_case",
    "truncate",
]
