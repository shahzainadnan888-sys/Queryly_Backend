"""Identifier generation helpers.

Provides UUIDv4 identifiers, time-sortable UUIDv7 identifiers, prefixed
human-friendly ids and short slugs for correlation purposes.
"""

from __future__ import annotations

import os
import secrets
import string
import time
import uuid
from typing import Final

_BASE62_ALPHABET: Final[str] = string.digits + string.ascii_uppercase + string.ascii_lowercase
_UUID7_VERSION: Final[int] = 0x7000
_UUID_VARIANT_RFC4122: Final[int] = 0x8000


def new_uuid() -> uuid.UUID:
    """Return a random UUIDv4."""
    return uuid.uuid4()


def new_uuid_str() -> str:
    """Return a random UUIDv4 as its canonical string form."""
    return str(uuid.uuid4())


def new_uuid7() -> uuid.UUID:
    """Return a time-ordered UUIDv7.

    UUIDv7 embeds a millisecond Unix timestamp in its most significant bits,
    which keeps generated primary keys index-friendly.

    Returns:
        A UUIDv7 instance.
    """
    unix_ms = int(time.time() * 1000) & 0xFFFFFFFFFFFF
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF
    rand_b = int.from_bytes(os.urandom(8), "big") & 0x3FFFFFFFFFFFFFFF

    high = (unix_ms << 16) | _UUID7_VERSION | rand_a
    low = _UUID_VARIANT_RFC4122 << 48 | rand_b & 0x3FFFFFFFFFFFFFFF
    return uuid.UUID(int=(high << 64) | low)


def new_request_id() -> str:
    """Return an identifier suitable for request correlation."""
    return str(uuid.uuid4())


def short_id(length: int = 12) -> str:
    """Return a short, URL-safe, collision-resistant identifier.

    Args:
        length: Number of characters to generate.

    Returns:
        A base62 identifier of the requested length.

    Raises:
        ValueError: If ``length`` is not positive.
    """
    if length <= 0:
        raise ValueError("length must be a positive integer.")
    return "".join(secrets.choice(_BASE62_ALPHABET) for _ in range(length))


def prefixed_id(prefix: str, length: int = 12) -> str:
    """Return a namespaced identifier such as ``usr_a91bc0f2d3e4``.

    Args:
        prefix: Short resource prefix.
        length: Number of random characters appended after the prefix.

    Returns:
        The prefixed identifier.

    Raises:
        ValueError: If ``prefix`` is empty.
    """
    cleaned = prefix.strip().strip("_")
    if not cleaned:
        raise ValueError("prefix must be a non-empty string.")
    return f"{cleaned}_{short_id(length)}"


def is_valid_uuid(value: str) -> bool:
    """Return ``True`` when ``value`` is a well-formed UUID string."""
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return True


__all__ = [
    "is_valid_uuid",
    "new_request_id",
    "new_uuid",
    "new_uuid7",
    "new_uuid_str",
    "prefixed_id",
    "short_id",
]
