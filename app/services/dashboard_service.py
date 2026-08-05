"""What a user sees when they open the app.

The dashboard answers "what have I been doing here" in one request: how much
they have chatted and searched, what they saved, and what happened recently.
Every figure comes from a count or a small ordered read — nothing here scans a
user's whole history, because a dashboard that gets slower the longer someone
uses the product is a dashboard that gets removed.

The whole payload is cached under the user's scope, so it is invalidated by the
same write that invalidates their conversation list.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from app.common.enums import SearchType
from app.core.config import Settings
from app.core.constants import CacheNamespace, CacheScope
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.favorite_repository import FavoriteRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.search_history_repository import SearchHistoryRepository
from app.schemas.dashboard import (
    ActivityEntry,
    AIUsageSummary,
    ChatSummary,
    DashboardSummary,
    FavoriteSummary,
    SearchUsageSummary,
)
from app.schemas.pagination import PaginationParams
from app.services.base import BaseService
from app.services.cache_service import CacheService
from app.utils.serialization import model_loader

#: Entries shown in the recent-activity feed.
_ACTIVITY_LIMIT: Final[int] = 10
#: Window the "this week" figures cover.
_RECENT_WINDOW_DAYS: Final[int] = 7


class DashboardService(BaseService):
    """Aggregates a user's activity into one summary."""

    def __init__(
        self,
        *,
        conversations: ConversationRepository,
        messages: MessageRepository,
        history: SearchHistoryRepository,
        favorites: FavoriteRepository,
        cache: CacheService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the repositories it reads.

        Args:
            conversations: Repository owning conversation persistence.
            messages: Repository owning message persistence.
            history: Repository owning search and location history.
            favorites: Repository owning bookmarks.
            cache: Application cache holding the rendered summary.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=conversations.session, config=config)
        self.conversations = conversations
        self.messages = messages
        self.history = history
        self.favorites = favorites
        self.cache_service = cache

    async def summary(self, user_id: uuid.UUID) -> DashboardSummary:
        """Return the full dashboard for a user.

        Args:
            user_id: Account to summarise.

        Returns:
            Chat, search, favourite and usage figures plus a recent-activity
            feed, served from the cache when one is warm.
        """
        if self.cache_service is None:
            return await self._build(user_id)

        key = await self.cache_service.build_key(
            CacheNamespace.DASHBOARD, scope=CacheScope.USER, scope_id=user_id
        )
        summary = await self.cache_service.get_or_set(
            key,
            lambda: self._build(user_id),
            namespace=CacheNamespace.DASHBOARD,
            loader=model_loader(DashboardSummary),
        )
        return summary if isinstance(summary, DashboardSummary) else await self._build(user_id)

    async def _build(self, user_id: uuid.UUID) -> DashboardSummary:
        """Read every figure the dashboard shows."""
        since = datetime.now(UTC) - timedelta(days=_RECENT_WINDOW_DAYS)

        states = await self.conversations.count_by_state(user_id)
        message_counts = await self.messages.count_by_role_for_user(user_id)
        tokens = await self.conversations.total_tokens_for_user(user_id)

        search_total = await self.history.count(filters={"user_id": user_id})
        by_type = await self.history.count_by_type(user_id)
        cached_searches = await self.history.count_cached(user_id)
        favorite_counts = await self.favorites.count_by_type(user_id)

        return DashboardSummary(
            chats=ChatSummary(
                total=states["total"],
                archived=states["archived"],
                pinned=states["pinned"],
                messages=sum(message_counts.values()),
                messages_sent=sum(
                    count for role, count in message_counts.items() if role.value == "user"
                ),
            ),
            searches=SearchUsageSummary(
                total=search_total,
                web=sum(
                    count
                    for search_type, count in by_type.items()
                    if search_type is not SearchType.MAP
                ),
                map=by_type.get(SearchType.MAP, 0),
                cached=cached_searches,
                cache_hit_rate=(round(cached_searches / search_total, 4) if search_total else 0.0),
                by_type={
                    search_type.value: count for search_type, count in sorted(by_type.items())
                },
            ),
            favorites=FavoriteSummary(
                total=sum(favorite_counts.values()),
                by_type={
                    favorite_type.value: count
                    for favorite_type, count in sorted(favorite_counts.items())
                },
            ),
            ai_usage=AIUsageSummary(
                total_tokens=tokens,
                conversations=states["total"],
                average_tokens_per_conversation=(
                    round(tokens / states["total"], 2) if states["total"] else 0.0
                ),
            ),
            recent_activity=await self._recent_activity(user_id),
            since=since,
            generated_at=datetime.now(UTC),
        )

    async def _recent_activity(self, user_id: uuid.UUID) -> list[ActivityEntry]:
        """Return the most recent things the user did, newest first.

        Conversations and searches are read separately — they live in different
        tables with different shapes — then merged and trimmed. Each side is
        limited before the merge, so the cost does not grow with history.

        Args:
            user_id: Account whose activity to read.

        Returns:
            At most :data:`_ACTIVITY_LIMIT` entries.
        """
        params = PaginationParams(page=1, page_size=_ACTIVITY_LIMIT)
        threads = await self.conversations.list_by_activity(user_id, params)
        searches = await self.history.paginate(params, filters={"user_id": user_id})

        entries: list[ActivityEntry] = [
            ActivityEntry(
                kind="conversation",
                title=conversation.title,
                reference=str(conversation.id),
                occurred_at=conversation.last_message_at or conversation.created_at,
                details={"messages": None, "model": conversation.model},
            )
            for conversation in threads.items
        ]
        entries.extend(
            ActivityEntry(
                kind="search",
                title=entry.query,
                reference=str(entry.id),
                occurred_at=entry.created_at,
                details={
                    "search_type": entry.search_type.value,
                    "provider": entry.provider,
                    "results": entry.result_count,
                },
            )
            for entry in searches.items
        )

        entries.sort(key=lambda item: item.occurred_at, reverse=True)
        return entries[:_ACTIVITY_LIMIT]

    async def invalidate(self, user_id: uuid.UUID) -> None:
        """Drop the cached dashboard after something the user did changed it."""
        if self.cache_service is None:
            return
        await self.cache_service.invalidate_user(user_id)

    def describe(self) -> dict[str, Any]:
        """Return the windows the dashboard reports over, for documentation."""
        return {"activity_entries": _ACTIVITY_LIMIT, "recent_window_days": _RECENT_WINDOW_DAYS}


__all__ = ["DashboardService"]
