"""Per-account interface and behaviour preferences.

Split from :class:`~app.models.user.User` deliberately. The account row is read
on *every* authenticated request to resolve the caller, while these preferences
are read only when rendering the interface — keeping them in their own table
stops a widening list of toggles from inflating the hottest query in the
application.

The four preferences that are read alongside the identity itself — theme,
accent, language and timezone — stay on the user row for that same reason: they
are needed wherever the account is, so a second round trip to fetch them would
cost more than the column does.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import ImageQuality
from app.core.constants import (
    DEFAULT_SEARCH_RADIUS_METERS,
    MAX_SEARCH_RADIUS_METERS,
    MIN_SEARCH_RADIUS_METERS,
    MODEL_NAME_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column

if TYPE_CHECKING:
    from app.models.user import User


class UserSettings(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """The preferences a user has expressed for how the product behaves.

    Every column carries a default, so a user who has never opened the settings
    screen still has a complete, valid row — the service creates one on first
    read rather than leaving the relationship empty and forcing every caller to
    handle ``None``.
    """

    __tablename__ = "user_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
        doc="Account these preferences belong to; exactly one row per account.",
    )

    # ------------------------------------------------------------------
    # Interface
    # ------------------------------------------------------------------
    sidebar_collapsed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the navigation sidebar starts collapsed.",
    )
    animations_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        doc="Whether interface transitions are animated.",
    )

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    notifications_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        doc="Whether in-product notifications are delivered.",
    )
    sound_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
        doc="Whether notifications play a sound.",
    )

    # ------------------------------------------------------------------
    # Feature defaults
    # ------------------------------------------------------------------
    image_quality: Mapped[ImageQuality] = mapped_column(
        enum_column(ImageQuality, "image_quality"),
        nullable=False,
        default=ImageQuality.STANDARD,
        server_default=ImageQuality.STANDARD.value,
        doc="Fidelity requested from the image-generation provider.",
    )
    search_radius_meters: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_SEARCH_RADIUS_METERS,
        server_default=str(DEFAULT_SEARCH_RADIUS_METERS),
        doc="Radius applied to a nearby search when the caller names none.",
    )
    ai_model: Mapped[str | None] = mapped_column(
        String(MODEL_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Preferred chat model; ``NULL`` follows the deployment default.",
    )

    user: Mapped[User] = relationship(back_populates="settings", lazy="raise")

    __table_args__ = (
        CheckConstraint(
            f"search_radius_meters >= {MIN_SEARCH_RADIUS_METERS} "
            f"AND search_radius_meters <= {MAX_SEARCH_RADIUS_METERS}",
            name="search_radius_range",
        ),
    )

    def __repr__(self) -> str:
        """Return a debug representation identifying the owning account."""
        return f"<UserSettings user_id={self.user_id!r}>"


__all__ = ["UserSettings"]
