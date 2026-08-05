"""Search history model."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import SearchType
from app.core.constants import PROVIDER_MAX_LENGTH, SEARCH_QUERY_MAX_LENGTH
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import CoordinatesMixin, coordinate_constraints, enum_column

if TYPE_CHECKING:
    from app.models.user import User


class SearchHistory(Base, UUIDPrimaryKeyMixin, TimestampMixin, CoordinatesMixin):
    """A query issued by a user, optionally anchored to a location."""

    __tablename__ = "search_history"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="User who issued the query.",
    )
    query: Mapped[str] = mapped_column(
        String(SEARCH_QUERY_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Raw query text as typed by the user.",
    )
    search_type: Mapped[SearchType] = mapped_column(
        enum_column(SearchType, "search_type"),
        nullable=False,
        default=SearchType.WEB,
        server_default=SearchType.WEB.value,
        doc="Category of search that was performed.",
    )

    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
        doc="Conversation the search was performed for, when it came from a chat turn.",
    )
    provider: Mapped[str | None] = mapped_column(
        String(PROVIDER_MAX_LENGTH),
        nullable=True,
        default=None,
        index=True,
        doc="Upstream provider that answered the search.",
    )
    result_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Number of results kept after ranking.",
    )
    radius_meters: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="Radius searched, for location searches.",
    )
    duration_ms: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Wall-clock time the search took, in milliseconds.",
    )
    cached: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the results came from the cache rather than the provider.",
    )

    user: Mapped[User] = relationship(back_populates="search_history", lazy="raise")

    __table_args__ = (
        CheckConstraint("char_length(trim(query)) > 0", name="query_not_blank"),
        CheckConstraint("result_count >= 0", name="result_count_non_negative"),
        CheckConstraint("duration_ms >= 0", name="duration_ms_non_negative"),
        CheckConstraint(
            "radius_meters IS NULL OR radius_meters > 0", name="radius_meters_positive"
        ),
        *coordinate_constraints(),
        Index("ix_search_history_user_id_created_at", "user_id", "created_at"),
        Index("ix_search_history_user_id_search_type", "user_id", "search_type"),
        # The history endpoints always filter on owner *and* kind, then order by
        # recency. Without the third column PostgreSQL has to sort every match;
        # with it the page is read straight off the index.
        Index(
            "ix_search_history_user_id_type_created_at",
            "user_id",
            "search_type",
            "created_at",
        ),
        Index("ix_search_history_created_at", "created_at"),
        Index("ix_search_history_coordinates", "latitude", "longitude"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the query."""
        return f"<SearchHistory id={self.id!r} query={self.query!r}>"


__all__ = ["SearchHistory"]
