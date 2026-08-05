"""JSON helpers for values that travel through Redis.

Everything cached is stored as UTF-8 JSON: it survives a client upgrade, it can
be read with ``redis-cli`` while debugging, and it cannot execute anything on
the way back in — which pickle cannot promise.

The encoder understands the types the domain actually caches: pydantic models,
UUIDs, datetimes, dates, decimals, enums, sets and paths.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePath
from typing import Any, Final

from pydantic import BaseModel

#: Separators without padding: the payload is machine-read, so every byte of
#: whitespace is wasted network and memory.
_SEPARATORS: Final[tuple[str, str]] = (",", ":")


def default_encoder(value: Any) -> Any:
    """Return a JSON-friendly form of a value :mod:`json` cannot encode.

    Args:
        value: The value the encoder stopped on.

    Returns:
        A representation built from JSON primitives.

    Raises:
        TypeError: If the value has no defined representation, which keeps an
            unserialisable object from being silently cached as its repr.
    """
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, uuid.UUID | PurePath | Path):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serialisable.")


def dumps(value: Any) -> str:
    """Serialise a value to compact JSON.

    Args:
        value: Any value the encoder understands.

    Returns:
        The JSON text.

    Raises:
        TypeError: If the value cannot be represented as JSON.
    """
    return json.dumps(value, default=default_encoder, separators=_SEPARATORS, ensure_ascii=False)


def loads(raw: str | bytes) -> Any:
    """Deserialise JSON text.

    Args:
        raw: The stored payload.

    Returns:
        The decoded value.

    Raises:
        ValueError: If the payload is not valid JSON.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def try_loads(raw: str | bytes | None) -> Any | None:
    """Deserialise JSON text, returning ``None`` instead of raising.

    Args:
        raw: The stored payload, or ``None``.

    Returns:
        The decoded value, or ``None`` when the payload is missing or corrupt.
    """
    if raw is None:
        return None
    try:
        return loads(raw)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None


def payload_size(raw: str) -> int:
    """Return the encoded size of a serialised payload, in bytes."""
    return len(raw.encode("utf-8"))


def model_loader[ModelT: BaseModel](model: type[ModelT]) -> Callable[[Any], ModelT]:
    """Return a callable rebuilding ``model`` from a decoded payload.

    Args:
        model: The pydantic model the payload came from.

    Returns:
        A validator suitable for :meth:`~app.services.cache_service.CacheService.get`.
    """

    def loader(payload: Any) -> ModelT:
        """Validate a decoded payload back into the model."""
        return model.model_validate(payload)

    return loader


def model_list_loader[ModelT: BaseModel](model: type[ModelT]) -> Callable[[Any], list[ModelT]]:
    """Return a callable rebuilding a list of ``model`` from a payload.

    Args:
        model: The pydantic model each item came from.

    Returns:
        A validator that rejects a payload that is not a list.
    """

    def loader(payload: Any) -> list[ModelT]:
        """Validate a decoded payload back into a list of models."""
        if not isinstance(payload, list):
            raise ValueError("Cached payload is not a list.")
        return [model.model_validate(item) for item in payload]

    return loader


__all__ = [
    "default_encoder",
    "dumps",
    "loads",
    "model_list_loader",
    "model_loader",
    "payload_size",
    "try_loads",
]
