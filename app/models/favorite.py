"""User favourites model."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import FavoriteType
from app.core.constants import EXTERNAL_ID_MAX_LENGTH, FAVORITE_TITLE_MAX_LENGTH
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column, json_default

if TYPE_CHECKING:
    from app.models.user import User


class Favorite(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """An entity a user bookmarked, identified by its upstream id.

    The ORM attribute is ``item_metadata`` because ``metadata`` is reserved by
    SQLAlchemy's declarative API; the underlying column is still named
    ``metadata`` and the API schemas expose it under that name.
    """

    __tablename__ = "favorites"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Owner of the favourite.",
    )
    title: Mapped[str] = mapped_column(
        String(FAVORITE_TITLE_MAX_LENGTH),
        nullable=False,
        doc="Display title of the bookmarked entity.",
    )
    type: Mapped[FavoriteType] = mapped_column(
        enum_column(FavoriteType, "favorite_type"),
        nullable=False,
        default=FavoriteType.OTHER,
        server_default=FavoriteType.OTHER.value,
        doc="Category of the bookmarked entity.",
    )
    external_id: Mapped[str] = mapped_column(
        String(EXTERNAL_ID_MAX_LENGTH),
        nullable=False,
        doc="Identifier of the entity in the upstream provider.",
    )
    item_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Provider payload kept alongside the bookmark.",
    )

    user: Mapped[User] = relationship(back_populates="favorites", lazy="raise")

    __table_args__ = (
        UniqueConstraint("user_id", "type", "external_id", name="uq_favorites_user_type_external"),
        CheckConstraint("char_length(trim(title)) > 0", name="title_not_blank"),
        CheckConstraint("char_length(trim(external_id)) > 0", name="external_id_not_blank"),
        Index("ix_favorites_user_id_created_at", "user_id", "created_at"),
        Index("ix_favorites_user_id_type", "user_id", "type"),
        Index("ix_favorites_created_at", "created_at"),
        Index("ix_favorites_metadata", "metadata", postgresql_using="gin"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the bookmark type."""
        return f"<Favorite id={self.id!r} type={self.type.value!r}>"


__all__ = ["Favorite"]
