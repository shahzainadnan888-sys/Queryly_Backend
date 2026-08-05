"""Shared type aliases used across layers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: Any value that can be serialised to JSON.
type JSONValue = str | int | float | bool | Sequence[JSONValue] | Mapping[str, JSONValue] | None

#: A JSON object.
type JSONDict = dict[str, Any]

#: Query-string / header style mapping.
type StringMap = dict[str, str]

__all__ = ["JSONDict", "JSONValue", "StringMap"]
