"""Activity timeline model.

An activity row is an audit record: it says what an account did, when, and from
where. Rows are written by background tasks so that recording history never
slows the request that produced it, and never fails it either — a timeline that
cannot be written is a degraded audit trail, not a failed action.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import ActivityType
from app.core.constants import (
    ACTIVITY_DESCRIPTION_MAX_LENGTH,
    ACTIVITY_TITLE_MAX_LENGTH,
    USER_AGENT_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column, json_default

if TYPE_CHECKING:
    from app.models.user import User


class Activity(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One auditable action taken on an account.

    The column holding structured context is named ``payload`` because
    ``metadata`` is reserved on a SQLAlchemy declarative class; the API exposes
    it as ``metadata``.
    """

    __tablename__ = "activities"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account that performed the action.",
    )
    activity_type: Mapped[ActivityType] = mapped_column(
        enum_column(ActivityType, "activity_type"),
        nullable=False,
        index=True,
        doc="What kind of action was taken.",
    )
    title: Mapped[str] = mapped_column(
        String(ACTIVITY_TITLE_MAX_LENGTH),
        nullable=False,
        doc="Short human-readable summary of the action.",
    )
    description: Mapped[str | None] = mapped_column(
        String(ACTIVITY_DESCRIPTION_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Optional longer explanation.",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Structured context about the action; exposed to the API as `metadata`.",
    )
    ip_address: Mapped[str | None] = mapped_column(
        INET,
        nullable=True,
        default=None,
        doc="Address the request came from, as far as the proxy chain reports it.",
    )
    user_agent: Mapped[str | None] = mapped_column(
        String(USER_AGENT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Client that made the request.",
    )

    user: Mapped[User] = relationship(back_populates="activities", lazy="raise")

    __table_args__ = (
        # The timeline is only ever read as "mine, newest first", optionally
        # narrowed to one kind of action.
        Index("ix_activities_user_created", "user_id", "created_at"),
        Index("ix_activities_user_type_created", "user_id", "activity_type", "created_at"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the action type."""
        return f"<Activity id={self.id!r} type={self.activity_type.value!r}>"


__all__ = ["Activity"]
