"""ORM models.

Every model module must be imported here so that Alembic autogeneration and
SQLAlchemy's mapper configuration see the complete metadata.
"""

from __future__ import annotations

from app.models.base import Base, SoftDeleteMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.business_search import BusinessSearch
from app.models.conversation import Conversation
from app.models.favorite import Favorite
from app.models.location_cache import LocationCache
from app.models.message import Message
from app.models.mixins import (
    CacheEntryMixin,
    CoordinatesMixin,
    RequiredCoordinatesMixin,
    coordinate_constraints,
    enum_column,
)
from app.models.search_history import SearchHistory
from app.models.user import User

__all__ = [
    "Base",
    "BusinessSearch",
    "CacheEntryMixin",
    "Conversation",
    "CoordinatesMixin",
    "Favorite",
    "LocationCache",
    "Message",
    "RequiredCoordinatesMixin",
    "SearchHistory",
    "SoftDeleteMixin",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "User",
    "coordinate_constraints",
    "enum_column",
]
