"""Cross-cutting types, enums and structural interfaces."""

from __future__ import annotations

from app.common.enums import (
    CacheNamespace,
    CacheProvider,
    FavoriteType,
    MessageRole,
    OrderDirection,
    SearchType,
    ServiceState,
)
from app.common.protocols import HealthCheckable, Lifecycle
from app.common.types import JSONDict, JSONValue, StringMap

__all__ = [
    "CacheNamespace",
    "CacheProvider",
    "FavoriteType",
    "HealthCheckable",
    "JSONDict",
    "JSONValue",
    "Lifecycle",
    "MessageRole",
    "OrderDirection",
    "SearchType",
    "ServiceState",
    "StringMap",
]
