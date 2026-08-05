"""Data access for the notification feed."""

from __future__ import annotations

import uuid
from typing import ClassVar

from sqlalchemy import func, select, update

from app.common.enums import NotificationCategory
from app.models.notification import Notification
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.datetime_utils import utc_now
from app.utils.pagination import apply_pagination


class NotificationRepository(BaseRepository[Notification]):
    """Queries over a user's notifications."""

    model = Notification
    searchable_fields: ClassVar[tuple[str, ...]] = ("title", "message")
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "priority"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "user_id",
        "type",
        "category",
        "priority",
        "read",
        "created_at",
    }

    async def get_for_user(
        self, notification_id: uuid.UUID, user_id: uuid.UUID
    ) -> Notification | None:
        """Return a notification only when it belongs to the given account.

        Args:
            notification_id: Entry to load.
            user_id: Account that must own it.

        Returns:
            The notification, or ``None``.
        """
        result = await self.session.execute(
            select(Notification).where(
                Notification.id == notification_id, Notification.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def paginate_for_user(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        category: NotificationCategory | None = None,
        unread_only: bool = False,
    ) -> Page[Notification]:
        """Return a page of an account's notifications, newest first.

        Args:
            user_id: Account whose feed is listed.
            params: Validated pagination parameters.
            category: Restrict to one grouping.
            unread_only: Keep only entries the user has not seen.

        Returns:
            A page of notifications.
        """
        statement = select(Notification).where(Notification.user_id == user_id)
        if category is not None:
            statement = statement.where(Notification.category == category)
        if unread_only:
            statement = statement.where(Notification.read.is_(False))

        total = await self._count_for(statement)
        page = apply_pagination(self._ordered(statement, params), params)
        result = await self.session.execute(page)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def count_unread(self, user_id: uuid.UUID) -> int:
        """Return how many entries an account has not seen.

        Args:
            user_id: Account to count for.

        Returns:
            The unread count.
        """
        result = await self.session.execute(
            select(func.count(Notification.id)).where(
                Notification.user_id == user_id, Notification.read.is_(False)
            )
        )
        return int(result.scalar_one())

    async def mark_all_read(self, user_id: uuid.UUID) -> int:
        """Mark every unread entry as seen.

        Args:
            user_id: Account whose feed is cleared.

        Returns:
            The number of entries changed. Restricting the update to unread
            rows keeps the earlier ``read_at`` stamps intact and makes the
            returned count meaningful.
        """
        statement = (
            update(Notification)
            .where(Notification.user_id == user_id, Notification.read.is_(False))
            .values(read=True, read_at=utc_now())
        )
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def delete_for_user(self, notification_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        """Remove one entry from an account's feed.

        Args:
            notification_id: Entry to remove.
            user_id: Account that must own it.

        Returns:
            ``True`` when an entry was removed.
        """
        notification = await self.get_for_user(notification_id, user_id)
        if notification is None:
            return False
        await self.delete(notification)
        return True

    async def clear_for_user(self, user_id: uuid.UUID) -> int:
        """Remove every entry from an account's feed.

        Args:
            user_id: Account whose feed is emptied.

        Returns:
            The number of entries removed.
        """
        return await self.delete_where(user_id=user_id)

    async def count_by_category(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return how many unread entries sit in each grouping.

        Args:
            user_id: Account to inspect.

        Returns:
            A mapping of category to unread count.
        """
        result = await self.session.execute(
            select(Notification.category, func.count(Notification.id))
            .where(Notification.user_id == user_id, Notification.read.is_(False))
            .group_by(Notification.category)
        )
        return {category.value: int(count) for category, count in result.all()}


__all__ = ["NotificationRepository"]
