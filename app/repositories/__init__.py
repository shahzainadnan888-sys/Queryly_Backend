"""Data-access layer implementing the repository pattern."""

from __future__ import annotations

from app.repositories.base import BaseRepository, Filters
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.cache import BaseCacheRepository
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.filters import (
    FilterCondition,
    FilterOperator,
    apply_filters,
    build_search_clause,
)
from app.repositories.location_cache_repository import LocationCacheRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.repositories.user_repository import UserRepository

__all__ = [
    "BaseCacheRepository",
    "BaseRepository",
    "BusinessSearchRepository",
    "ConversationRepository",
    "FavoriteRepository",
    "FilterCondition",
    "FilterOperator",
    "Filters",
    "LocationCacheRepository",
    "MessageRepository",
    "SearchHistoryRepository",
    "UserRepository",
    "apply_filters",
    "build_search_clause",
]
