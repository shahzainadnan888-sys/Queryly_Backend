"""Timezone-aware date and time helpers.

Every timestamp produced by the application is timezone-aware and expressed in
UTC; conversion to a local timezone is a presentation concern.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Final

ISO_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%S.%f%z"
DATE_FORMAT: Final[str] = "%Y-%m-%d"
DATETIME_FORMAT: Final[str] = "%Y-%m-%d %H:%M:%S"

_SECONDS_PER_MINUTE: Final[int] = 60
_SECONDS_PER_HOUR: Final[int] = 3600
_SECONDS_PER_DAY: Final[int] = 86_400


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def utc_today() -> date:
    """Return the current UTC calendar date."""
    return utc_now().date()


def timestamp() -> float:
    """Return the current UTC time as a POSIX timestamp."""
    return utc_now().timestamp()


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as a UTC-aware datetime.

    Naive datetimes are assumed to already represent UTC.

    Args:
        value: Datetime to normalise.

    Returns:
        A timezone-aware datetime in UTC.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def to_iso(value: datetime | date | None) -> str | None:
    """Serialise a date or datetime to an ISO-8601 string.

    Args:
        value: Value to serialise, may be ``None``.

    Returns:
        The ISO-8601 representation, or ``None`` when the input is ``None``.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    return value.isoformat()


def from_iso(value: str) -> datetime:
    """Parse an ISO-8601 string into a UTC-aware datetime.

    Args:
        value: ISO-8601 formatted timestamp. A trailing ``Z`` is accepted.

    Returns:
        The parsed UTC datetime.

    Raises:
        ValueError: If the value is not a valid ISO-8601 timestamp.
    """
    return ensure_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))


def add_minutes(value: datetime, minutes: int) -> datetime:
    """Return ``value`` shifted forward by ``minutes`` minutes."""
    return ensure_utc(value) + timedelta(minutes=minutes)


def add_days(value: datetime, days: int) -> datetime:
    """Return ``value`` shifted forward by ``days`` days."""
    return ensure_utc(value) + timedelta(days=days)


def expires_in(seconds: int) -> datetime:
    """Return the UTC timestamp ``seconds`` seconds into the future."""
    return utc_now() + timedelta(seconds=seconds)


def is_expired(value: datetime) -> bool:
    """Return ``True`` when ``value`` lies in the past."""
    return ensure_utc(value) <= utc_now()


def elapsed_since(value: datetime) -> float:
    """Return the number of seconds elapsed since ``value``."""
    return (utc_now() - ensure_utc(value)).total_seconds()


def humanize_duration(seconds: float) -> str:
    """Render a duration in seconds as a compact human-readable string.

    Args:
        seconds: Duration in seconds.

    Returns:
        A string such as ``"2d 3h 4m 5s"`` or ``"250ms"``.
    """
    if seconds < 1:
        return f"{seconds * 1000:.0f}ms"

    remaining = int(seconds)
    days, remaining = divmod(remaining, _SECONDS_PER_DAY)
    hours, remaining = divmod(remaining, _SECONDS_PER_HOUR)
    minutes, secs = divmod(remaining, _SECONDS_PER_MINUTE)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


__all__ = [
    "DATETIME_FORMAT",
    "DATE_FORMAT",
    "ISO_FORMAT",
    "add_days",
    "add_minutes",
    "elapsed_since",
    "ensure_utc",
    "expires_in",
    "from_iso",
    "humanize_duration",
    "is_expired",
    "timestamp",
    "to_iso",
    "utc_now",
    "utc_today",
]
