"""In-product notification model."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import (
    NotificationCategory,
    NotificationPriority,
    NotificationType,
)
from app.core.constants import (
    ACTION_URL_MAX_LENGTH,
    NOTIFICATION_ICON_MAX_LENGTH,
    NOTIFICATION_TITLE_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column, json_default
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.user import User


class Notification(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Something that happened which a user should be told about.

    ``read`` is stored rather than derived from a "last seen" timestamp so that
    a single entry can be dismissed without marking everything older as read —
    a feed where opening one item silently clears the rest loses information the
    user wanted.

    The column is named ``payload`` rather than ``metadata`` because
    ``metadata`` is reserved on a SQLAlchemy declarative class; the API still
    exposes it as ``metadata``.
    """

    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account the notification belongs to.",
    )
    type: Mapped[NotificationType] = mapped_column(
        enum_column(NotificationType, "notification_type"),
        nullable=False,
        index=True,
        doc="The specific event being reported.",
    )
    category: Mapped[NotificationCategory] = mapped_column(
        enum_column(NotificationCategory, "notification_category"),
        nullable=False,
        index=True,
        doc="Broad grouping used to filter the feed.",
    )
    priority: Mapped[NotificationPriority] = mapped_column(
        enum_column(NotificationPriority, "notification_priority"),
        nullable=False,
        default=NotificationPriority.NORMAL,
        server_default=NotificationPriority.NORMAL.value,
        doc="How prominently the notification should be surfaced.",
    )
    title: Mapped[str] = mapped_column(
        String(NOTIFICATION_TITLE_MAX_LENGTH),
        nullable=False,
        doc="Short headline.",
    )
    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="Body text explaining what happened.",
    )
    icon: Mapped[str | None] = mapped_column(
        String(NOTIFICATION_ICON_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Icon identifier the interface renders alongside the entry.",
    )
    read: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the user has seen this entry.",
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the entry was marked read, in UTC.",
    )
    action_url: Mapped[str | None] = mapped_column(
        String(ACTION_URL_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Where the interface should navigate when the entry is clicked.",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Structured context about the event; exposed to the API as `metadata`.",
    )

    user: Mapped[User] = relationship(back_populates="notifications", lazy="raise")

    __table_args__ = (
        # The feed is always "mine, newest first", and the unread badge is the
        # same query with one more predicate — a partial index on the unread
        # rows keeps the badge cheap as read history accumulates.
        Index("ix_notifications_user_created", "user_id", "created_at"),
        Index(
            "ix_notifications_user_unread",
            "user_id",
            postgresql_where="read = false",
        ),
        Index("ix_notifications_user_category", "user_id", "category"),
    )

    def mark_read(self) -> bool:
        """Mark the notification as seen.

        Returns:
            ``True`` when this call changed the state, so a caller can keep a
            cached unread counter accurate without re-counting.
        """
        if self.read:
            return False
        self.read = True
        self.read_at = utc_now()
        return True

    def __repr__(self) -> str:
        """Return a debug representation including the type and read state."""
        return f"<Notification id={self.id!r} type={self.type.value!r} read={self.read!r}>"


__all__ = ["Notification"]
