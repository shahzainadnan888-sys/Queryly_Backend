"""Scheduled property viewings."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import TYPE_CHECKING

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, Time
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import VisitStatus
from app.core.constants import SUPPORT_TEXT_MAX_LENGTH
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.property import Property
    from app.models.user import User


class PropertyVisit(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A viewing a user has booked for a property.

    The date and the time are stored as separate columns rather than one
    timestamp because a viewing is agreed in the property's local terms — "the
    14th at 4pm" — and re-deriving that from an instant would make a slot drift
    across a daylight-saving boundary.
    """

    __tablename__ = "property_visits"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account that booked the viewing.",
    )
    property_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("properties.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Property being viewed.",
    )
    visit_date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        doc="Local date of the viewing.",
    )
    visit_time: Mapped[time] = mapped_column(
        Time,
        nullable=False,
        doc="Local start time of the viewing.",
    )
    status: Mapped[VisitStatus] = mapped_column(
        enum_column(VisitStatus, "visit_status"),
        nullable=False,
        default=VisitStatus.SCHEDULED,
        server_default=VisitStatus.SCHEDULED.value,
        index=True,
        doc="Where the viewing is in its lifecycle.",
    )
    notes: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
        doc="Anything the visitor asked to be passed on.",
    )
    cancellation_reason: Mapped[str | None] = mapped_column(
        String(SUPPORT_TEXT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Why the viewing was cancelled, when it was.",
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the viewing was cancelled, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="visits", lazy="raise")
    # Named ``listing`` rather than ``property``: an attribute called
    # ``property`` would shadow the builtin decorator for the rest of the class
    # body, which the derived-state helpers below rely on.
    listing: Mapped[Property] = relationship(back_populates="visits", lazy="raise")

    __table_args__ = (
        # Drives "my upcoming viewings" and the duplicate-booking check.
        Index("ix_property_visits_user_status_date", "user_id", "status", "visit_date"),
        Index("ix_property_visits_property_date", "property_id", "visit_date"),
        Index("ix_property_visits_date_time", "visit_date", "visit_time"),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        """Whether the viewing is still expected to happen."""
        return self.status.is_open

    @property
    def scheduled_for(self) -> datetime:
        """Return the booked date and time combined into one value."""
        return datetime.combine(self.visit_date, self.visit_time)

    def cancel(self, reason: str | None = None) -> None:
        """Cancel the viewing and record why.

        Args:
            reason: Optional explanation supplied by whoever cancelled.
        """
        self.status = VisitStatus.CANCELLED
        self.cancellation_reason = reason
        self.cancelled_at = utc_now()

    def reschedule(self, *, visit_date: date, visit_time: time) -> None:
        """Move the viewing to a new slot.

        Args:
            visit_date: New local date.
            visit_time: New local start time.
        """
        self.visit_date = visit_date
        self.visit_time = visit_time
        self.status = VisitStatus.RESCHEDULED

    def __repr__(self) -> str:
        """Return a debug representation including the slot and status."""
        return (
            f"<PropertyVisit id={self.id!r} "
            f"when={self.visit_date!s} {self.visit_time!s} status={self.status.value!r}>"
        )


__all__ = ["PropertyVisit"]
