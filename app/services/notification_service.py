"""The in-product notification feed.

Notifications are written from **background tasks**, never inline. Telling a
user their ticket was raised is not worth making them wait for, and a feed that
cannot be written must not fail the action it was reporting — the ticket exists
either way.

The unread count is cached because a badge is read on nearly every page load
while it changes rarely. The cache is *adjusted* rather than dropped whenever
the service knows the delta, so a busy feed does not re-count on every write.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.common.enums import (
    NotificationCategory,
    NotificationPriority,
    NotificationType,
)
from app.core.config import Settings
from app.core.constants import (
    NOTIFICATION_COUNT_NAMESPACE,
    NOTIFICATION_COUNT_TTL_SECONDS,
)
from app.core.exceptions import NotificationNotFoundError
from app.models.notification import Notification
from app.repositories.notification_repository import NotificationRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService

#: Which grouping and icon each event belongs to. Declared centrally so a
#: caller raising a notification names only the event, and the presentation of
#: that event is consistent everywhere it is raised from.
_PRESENTATION: Final[dict[NotificationType, tuple[NotificationCategory, str]]] = {
    NotificationType.CHAT_COMPLETED: (NotificationCategory.CHAT, "message-circle"),
    NotificationType.CHAT_FAILED: (NotificationCategory.CHAT, "alert-circle"),
    NotificationType.SEARCH_COMPLETED: (NotificationCategory.SEARCH, "search"),
    NotificationType.PROPERTY_VISIT_SCHEDULED: (NotificationCategory.PROPERTY, "calendar-check"),
    NotificationType.VISIT_CANCELLED: (NotificationCategory.PROPERTY, "calendar-x"),
    NotificationType.SUPPORT_TICKET_CREATED: (NotificationCategory.SUPPORT, "life-buoy"),
    NotificationType.COMPLAINT_CREATED: (NotificationCategory.SUPPORT, "flag"),
    NotificationType.REFUND_REQUESTED: (NotificationCategory.SUPPORT, "receipt"),
    NotificationType.REFUND_APPROVED: (NotificationCategory.SUPPORT, "check-circle"),
    NotificationType.REFUND_REJECTED: (NotificationCategory.SUPPORT, "x-circle"),
    NotificationType.ACCOUNT_UPDATED: (NotificationCategory.ACCOUNT, "user"),
    NotificationType.PASSWORD_CHANGED: (NotificationCategory.ACCOUNT, "key"),
    NotificationType.AVATAR_UPDATED: (NotificationCategory.ACCOUNT, "image"),
    NotificationType.THEME_CHANGED: (NotificationCategory.ACCOUNT, "palette"),
    NotificationType.ACCENT_CHANGED: (NotificationCategory.ACCOUNT, "droplet"),
    NotificationType.IMAGE_GENERATED: (NotificationCategory.IMAGE, "sparkles"),
    NotificationType.SYSTEM_ANNOUNCEMENT: (NotificationCategory.SYSTEM, "megaphone"),
    NotificationType.AI_ERROR: (NotificationCategory.CHAT, "alert-triangle"),
    NotificationType.WEB_SEARCH_ERROR: (NotificationCategory.SEARCH, "alert-triangle"),
    NotificationType.NEARBY_SEARCH_ERROR: (NotificationCategory.SEARCH, "alert-triangle"),
}

#: Events serious enough to surface above the rest of the feed.
_HIGH_PRIORITY: Final[frozenset[NotificationType]] = frozenset(
    {
        NotificationType.PASSWORD_CHANGED,
        NotificationType.REFUND_APPROVED,
        NotificationType.REFUND_REJECTED,
        NotificationType.CHAT_FAILED,
        NotificationType.AI_ERROR,
        NotificationType.SYSTEM_ANNOUNCEMENT,
    }
)


@dataclass(frozen=True, slots=True)
class NotificationDraft:
    """A notification about to be raised."""

    user_id: uuid.UUID
    type: NotificationType
    title: str
    message: str
    action_url: str | None = None
    metadata: dict[str, Any] | None = None
    priority: NotificationPriority | None = None


class NotificationService(BaseService):
    """Writes and reads a user's notification feed."""

    def __init__(
        self,
        notifications: NotificationRepository,
        *,
        cache: Redis | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the repository and the cache the unread badge lives in.

        Args:
            notifications: Repository over the feed.
            cache: Redis client used for the unread counter. Optional: without
                it the count is computed from the database every time, which
                is correct but slower.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=notifications.session, cache=cache, config=config)
        self.notifications = notifications

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    async def create(self, draft: NotificationDraft) -> Notification:
        """Raise a notification.

        Args:
            draft: What to tell the user.

        Returns:
            The persisted notification.
        """
        category, icon = _PRESENTATION.get(draft.type, (NotificationCategory.SYSTEM, "bell"))
        notification = await self.notifications.create(
            user_id=draft.user_id,
            type=draft.type,
            category=category,
            priority=draft.priority or self._default_priority(draft.type),
            title=draft.title,
            message=draft.message,
            icon=icon,
            action_url=draft.action_url,
            payload=draft.metadata or {},
        )
        await self._adjust_unread(draft.user_id, delta=1)
        return notification

    async def notify(
        self,
        *,
        user_id: uuid.UUID,
        type: NotificationType,
        title: str,
        message: str,
        action_url: str | None = None,
        metadata: dict[str, Any] | None = None,
        priority: NotificationPriority | None = None,
    ) -> Notification | None:
        """Raise a notification, swallowing any failure.

        The entry point for background tasks. A feed that cannot be written is
        a degraded feed, not a failed action: the ticket was still raised, the
        image was still generated, and reporting that is worth less than the
        thing itself.

        Args:
            user_id: Account to notify.
            type: The event being reported.
            title: Short headline.
            message: Body text.
            action_url: Where the interface should navigate on a click.
            metadata: Structured context about the event.
            priority: Explicit priority; derived from the type when omitted.

        Returns:
            The notification, or ``None`` when it could not be written.
        """
        try:
            return await self.create(
                NotificationDraft(
                    user_id=user_id,
                    type=type,
                    title=title,
                    message=message,
                    action_url=action_url,
                    metadata=metadata,
                    priority=priority,
                )
            )
        except Exception:
            self.log.opt(exception=True).warning(
                "Could not raise a {} notification for account {}", type.value, user_id
            )
            return None

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    async def list_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        category: NotificationCategory | None = None,
        unread_only: bool = False,
    ) -> Page[Notification]:
        """Return a page of an account's feed, newest first.

        Args:
            user_id: Account whose feed is listed.
            params: Validated pagination parameters.
            category: Restrict to one grouping.
            unread_only: Keep only entries the user has not seen.

        Returns:
            A page of notifications.
        """
        return await self.notifications.paginate_for_user(
            user_id, params, category=category, unread_only=unread_only
        )

    async def unread_count(self, user_id: uuid.UUID) -> int:
        """Return how many entries an account has not seen.

        Served from the cache when it is warm. A cache miss, or a cache that is
        unreachable, falls through to the database — a badge is not worth an
        error, and the number is cheap to recompute.

        Args:
            user_id: Account to count for.

        Returns:
            The unread count.
        """
        key = self._count_key(user_id)
        if self.has_cache:
            try:
                cached = await self.cache.get(key)
                if cached is not None:
                    return int(cached)
            except (RedisError, OSError, ValueError):
                self.log.debug("Unread counter unavailable; counting in the database")

        count = await self.notifications.count_unread(user_id)
        await self._store_unread(user_id, count)
        return count

    async def breakdown(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return the unread count in each grouping.

        Args:
            user_id: Account to inspect.

        Returns:
            A mapping of category to unread count.
        """
        return await self.notifications.count_by_category(user_id)

    # ------------------------------------------------------------------
    # State changes
    # ------------------------------------------------------------------
    async def mark_read(self, notification_id: uuid.UUID, user_id: uuid.UUID) -> Notification:
        """Mark one entry as seen.

        Args:
            notification_id: Entry to mark.
            user_id: Account that must own it.

        Returns:
            The updated notification.

        Raises:
            NotificationNotFoundError: If it is missing or owned by someone else.
        """
        notification = await self.notifications.get_for_user(notification_id, user_id)
        if notification is None:
            raise NotificationNotFoundError()

        if notification.mark_read():
            await self.session.flush()
            await self._adjust_unread(user_id, delta=-1)
        return notification

    async def mark_all_read(self, user_id: uuid.UUID) -> int:
        """Mark every unread entry as seen.

        Args:
            user_id: Account whose feed is cleared.

        Returns:
            The number of entries changed.
        """
        changed = await self.notifications.mark_all_read(user_id)
        await self._store_unread(user_id, 0)
        return changed

    async def delete(self, notification_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Remove one entry from an account's feed.

        Args:
            notification_id: Entry to remove.
            user_id: Account that must own it.

        Raises:
            NotificationNotFoundError: If it is missing or owned by someone else.
        """
        notification = await self.notifications.get_for_user(notification_id, user_id)
        if notification is None:
            raise NotificationNotFoundError()

        was_unread = not notification.read
        await self.notifications.delete(notification)
        if was_unread:
            await self._adjust_unread(user_id, delta=-1)

    async def clear(self, user_id: uuid.UUID) -> int:
        """Empty an account's feed.

        Args:
            user_id: Account whose feed is emptied.

        Returns:
            The number of entries removed.
        """
        removed = await self.notifications.clear_for_user(user_id)
        await self._store_unread(user_id, 0)
        return removed

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _default_priority(event: NotificationType) -> NotificationPriority:
        """Return the priority an event is raised at by default."""
        return NotificationPriority.HIGH if event in _HIGH_PRIORITY else NotificationPriority.NORMAL

    def _count_key(self, user_id: uuid.UUID) -> str:
        """Return the cache key holding an account's unread counter."""
        return f"{self.settings.REDIS_KEY_PREFIX}:{NOTIFICATION_COUNT_NAMESPACE}:{user_id}"

    async def _store_unread(self, user_id: uuid.UUID, count: int) -> None:
        """Write the unread counter, ignoring a cache failure."""
        if not self.has_cache:
            return
        try:
            await self.cache.set(self._count_key(user_id), count, ex=NOTIFICATION_COUNT_TTL_SECONDS)
        except (RedisError, OSError):
            self.log.debug("Could not write the unread counter for account {}", user_id)

    async def _adjust_unread(self, user_id: uuid.UUID, *, delta: int) -> None:
        """Move the cached unread counter by ``delta``.

        Adjusted rather than invalidated so a busy feed does not re-count on
        every write. A counter that is absent is left absent — incrementing
        from nothing would invent a total — and the next read recomputes it.

        Args:
            user_id: Account whose counter moves.
            delta: How far to move it.
        """
        if not self.has_cache:
            return
        key = self._count_key(user_id)
        try:
            if not await self.cache.exists(key):
                return
            updated = await self.cache.incrby(key, delta)
            if updated < 0:
                # The cache drifted from the table. Drop it rather than show a
                # negative badge; the next read recomputes from the database.
                await self.cache.delete(key)
            else:
                await self.cache.expire(key, NOTIFICATION_COUNT_TTL_SECONDS)
        except (RedisError, OSError):
            self.log.debug("Could not adjust the unread counter for account {}", user_id)


__all__ = ["NotificationDraft", "NotificationService"]
