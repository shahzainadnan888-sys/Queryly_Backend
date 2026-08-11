"""Photographs belonging to a property listing.

An image is stored as a *key* into the file store, never as a URL and never as
bytes in a column: the key is what survives a change of storage backend, the
URL is derived from it on the way out, and the bytes belong in the object store
where they can be served without going through the database.

**A photograph belongs to exactly one listing.** The foreign key is not
nullable and the storage key is unique, so an image cannot be shared between
two properties by accident — showing the same photograph on a second listing
means uploading it there, which creates a second row with its own key.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import (
    FILENAME_MAX_LENGTH,
    PROPERTY_IMAGE_ALT_MAX_LENGTH,
    STORAGE_KEY_MAX_LENGTH,
)
from app.core.storage import public_url
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.property import Property

#: Longest MIME type stored alongside an image.
_CONTENT_TYPE_MAX_LENGTH = 100


class PropertyImage(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One photograph of a listing.

    Exactly one image per property may carry ``is_primary``; that is enforced
    by a partial unique index rather than by the service alone, so two
    concurrent uploads cannot both win the lead slot.
    """

    __tablename__ = "property_images"

    property_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("properties.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Listing the photograph belongs to.",
    )
    storage_key: Mapped[str] = mapped_column(
        String(STORAGE_KEY_MAX_LENGTH),
        nullable=False,
        doc=(
            "Backend-agnostic key the file is stored under, e.g. "
            "`properties/{id}/gallery/6f1c….jpg`. The URL is derived from it."
        ),
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether this is the listing's lead image, returned as `thumbnail`.",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Position within the gallery; lower sorts first.",
    )
    content_type: Mapped[str] = mapped_column(
        String(_CONTENT_TYPE_MAX_LENGTH),
        nullable=False,
        doc="MIME type the bytes were identified as, never what was declared.",
    )
    size_bytes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Size of the stored file.",
    )
    original_filename: Mapped[str | None] = mapped_column(
        String(FILENAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Name the uploader's file had, kept for display only.",
    )
    alt_text: Mapped[str | None] = mapped_column(
        String(PROPERTY_IMAGE_ALT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Short description of what the photograph shows, for screen readers.",
    )

    listing: Mapped[Property] = relationship(back_populates="images", lazy="raise")

    __table_args__ = (
        # One lead image per listing. A partial index rather than a plain
        # unique constraint: the restriction applies to the primary, and any
        # number of gallery images may sit alongside it.
        Index(
            "uq_property_images_one_primary",
            "property_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
        # Drives the ordered read behind `thumbnail` and `gallery`.
        Index("ix_property_images_property_order", "property_id", "sort_order", "created_at"),
        UniqueConstraint("storage_key", name="uq_property_images_storage_key"),
        CheckConstraint("sort_order >= 0", name="sort_order_non_negative"),
        CheckConstraint("size_bytes >= 0", name="size_bytes_non_negative"),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def url(self) -> str:
        """Return the URL the photograph is served from."""
        return public_url(self.storage_key) or ""

    def __repr__(self) -> str:
        """Return a debug representation including the listing and role."""
        return (
            f"<PropertyImage id={self.id!r} property_id={self.property_id!r} "
            f"primary={self.is_primary!r}>"
        )


__all__ = ["PropertyImage"]
