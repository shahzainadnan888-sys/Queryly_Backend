"""AI image-generation job model."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import ImageProvider, ImageQuality, ImageStatus
from app.core.constants import (
    ACTION_URL_MAX_LENGTH,
    MAX_IMAGE_DIMENSION,
    MIN_IMAGE_DIMENSION,
    SUPPORT_TEXT_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column

if TYPE_CHECKING:
    from app.models.user import User


class GeneratedImage(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One image-generation job and, once it finishes, its result.

    The row is written before the provider is called, in
    :attr:`ImageStatus.PENDING`. A job that dies mid-flight therefore leaves a
    record of what was asked for instead of vanishing, which is what makes the
    history honest and a retry possible.

    ``seed`` is a ``BIGINT``: providers routinely use the full 64-bit range, and
    a 32-bit column would silently reject a perfectly valid seed.
    """

    __tablename__ = "generated_images"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account that requested the image.",
    )
    prompt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="What the user asked to be drawn.",
    )
    negative_prompt: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
        doc="What the user asked to be kept out of the image.",
    )
    provider: Mapped[ImageProvider] = mapped_column(
        enum_column(ImageProvider, "image_provider"),
        nullable=False,
        index=True,
        doc="Backend that fulfilled the request.",
    )
    status: Mapped[ImageStatus] = mapped_column(
        enum_column(ImageStatus, "image_status"),
        nullable=False,
        default=ImageStatus.PENDING,
        server_default=ImageStatus.PENDING.value,
        index=True,
        doc="Where the job is in its lifecycle.",
    )
    quality: Mapped[ImageQuality] = mapped_column(
        enum_column(ImageQuality, "image_quality"),
        nullable=False,
        default=ImageQuality.STANDARD,
        server_default=ImageQuality.STANDARD.value,
        doc="Fidelity requested from the provider.",
    )
    width: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        doc="Requested width in pixels.",
    )
    height: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        doc="Requested height in pixels.",
    )
    seed: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        default=None,
        doc="Seed used, when the provider reports one; lets a result be reproduced.",
    )
    image_url: Mapped[str | None] = mapped_column(
        String(ACTION_URL_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Public URL of the finished image; ``NULL`` until the job completes.",
    )
    error: Mapped[str | None] = mapped_column(
        String(SUPPORT_TEXT_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Why the job failed, when it did.",
    )
    generation_time_ms: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="How long the provider took, in milliseconds.",
    )

    user: Mapped[User] = relationship(back_populates="generated_images", lazy="raise")

    __table_args__ = (
        CheckConstraint(
            f"width >= {MIN_IMAGE_DIMENSION} AND width <= {MAX_IMAGE_DIMENSION}",
            name="width_range",
        ),
        CheckConstraint(
            f"height >= {MIN_IMAGE_DIMENSION} AND height <= {MAX_IMAGE_DIMENSION}",
            name="height_range",
        ),
        CheckConstraint(
            "generation_time_ms IS NULL OR generation_time_ms >= 0",
            name="generation_time_non_negative",
        ),
        # A completed job must have produced something; a failed one must say
        # why. Enforced here so a half-written result cannot reach the history.
        CheckConstraint(
            "status <> 'completed' OR image_url IS NOT NULL",
            name="completed_has_image",
        ),
        CheckConstraint(
            "status <> 'failed' OR error IS NOT NULL",
            name="failed_has_error",
        ),
        Index("ix_generated_images_user_created", "user_id", "created_at"),
        Index("ix_generated_images_status_created", "status", "created_at"),
    )

    @property
    def is_complete(self) -> bool:
        """Whether the job produced a usable image."""
        return self.status is ImageStatus.COMPLETED and self.image_url is not None

    def __repr__(self) -> str:
        """Return a debug representation including the provider and status."""
        return (
            f"<GeneratedImage id={self.id!r} "
            f"provider={self.provider.value!r} status={self.status.value!r}>"
        )


__all__ = ["GeneratedImage"]
