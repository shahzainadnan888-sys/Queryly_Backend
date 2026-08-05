"""Declarative base and reusable ORM mixins.

Feature models introduced in later milestones inherit from :class:`Base` and
compose the mixins defined here so that primary keys, audit columns and soft
deletion behave identically across the schema.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from app.core.database import NAMING_CONVENTION
from app.utils.datetime_utils import utc_now
from app.utils.strings import to_snake_case


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    @declared_attr.directive
    def __tablename__(cls) -> str:
        """Derive the table name from the class name in ``snake_case``."""
        return to_snake_case(cls.__name__)

    def to_dict(self, *, exclude: set[str] | None = None) -> dict[str, Any]:
        """Return the mapped columns of the instance as a dictionary.

        Args:
            exclude: Column names to omit from the result.

        Returns:
            A mapping of column names to values.
        """
        skipped = exclude or set()
        return {
            column.name: getattr(self, column.name)
            for column in self.__table__.columns
            if column.name not in skipped
        }

    def __repr__(self) -> str:
        """Return a concise debug representation including the primary key."""
        identifier = getattr(self, "id", None)
        return f"<{type(self).__name__} id={identifier!r}>"


class UUIDPrimaryKeyMixin:
    """Adds a UUID primary key generated on the client side."""

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        doc="Primary identifier of the row.",
    )


class TimestampMixin:
    """Adds ``created_at``/``updated_at`` audit columns in UTC."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
        doc="Row creation time in UTC.",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
        doc="Last modification time in UTC.",
    )


class SoftDeleteMixin:
    """Adds soft-deletion support through a nullable ``deleted_at`` column."""

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="Soft-deletion time in UTC; ``NULL`` while the row is active.",
    )

    @property
    def is_deleted(self) -> bool:
        """Whether the row has been soft-deleted."""
        return self.deleted_at is not None

    def mark_deleted(self) -> None:
        """Stamp the row as soft-deleted."""
        self.deleted_at = utc_now()

    def restore(self) -> None:
        """Clear the soft-deletion stamp."""
        self.deleted_at = None


__all__ = ["Base", "SoftDeleteMixin", "TimestampMixin", "UUIDPrimaryKeyMixin"]
