"""Chat message model."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import MessageRole
from app.core.constants import MODEL_NAME_MAX_LENGTH
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column, json_default
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.conversation import Conversation


def _empty_list() -> list[Any]:
    """Return the default value for JSON array columns."""
    return []


class Message(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A single turn inside a conversation.

    Rows are deleted together with their parent conversation, both through the
    foreign key (``ON DELETE CASCADE``) and the ORM relationship.
    """

    __tablename__ = "messages"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Conversation this message belongs to.",
    )
    role: Mapped[MessageRole] = mapped_column(
        enum_column(MessageRole, "message_role"),
        nullable=False,
        doc="Author of the message.",
    )
    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="Message body, as Markdown.",
    )
    token_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Number of model tokens attributed to this message.",
    )
    latency_ms: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="How long the model took to produce this reply, in milliseconds.",
    )
    model: Mapped[str | None] = mapped_column(
        String(MODEL_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Model that produced this reply; ``NULL`` on a user message.",
    )
    attachments: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=_empty_list,
        server_default="[]",
        doc="Attachment descriptors: filename, size, mime type, URL and dimensions.",
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=json_default,
        server_default="{}",
        doc="Structured context about the turn; exposed to the API as `metadata`.",
    )

    # ------------------------------------------------------------------
    # Edit and regeneration history
    # ------------------------------------------------------------------
    edited: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the body has been changed since it was first written.",
    )
    edited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the body was last changed, in UTC.",
    )
    previous_versions: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=_empty_list,
        server_default="[]",
        doc=(
            "Superseded bodies, oldest first, each with the time it was "
            "replaced. Editing a message keeps what it used to say rather than "
            "overwriting it, so a thread can be read back as it actually ran."
        ),
    )
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        doc=(
            "The reply that replaced this one when it was regenerated. A "
            "regenerated turn keeps the earlier attempt and points at the newer "
            "one, so a user can compare them."
        ),
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages", lazy="raise")

    __table_args__ = (
        CheckConstraint("token_count >= 0", name="token_count_non_negative"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_non_negative"),
        # An edited message must say when; an unedited one must not claim a time.
        CheckConstraint("edited = (edited_at IS NOT NULL)", name="edited_at_matches_flag"),
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
        Index("ix_messages_created_at", "created_at"),
        Index("ix_messages_role", "role"),
    )

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    @property
    def is_superseded(self) -> bool:
        """Whether a newer generation has replaced this reply."""
        return self.superseded_by_id is not None

    @property
    def edit_count(self) -> int:
        """How many earlier bodies are retained for this message."""
        return len(self.previous_versions)

    def apply_edit(self, content: str) -> None:
        """Replace the body, keeping what it used to say.

        Args:
            content: The new body.
        """
        now = utc_now()
        # Reassigned rather than appended to: SQLAlchemy tracks a mutation of a
        # JSON column only when the attribute itself is set.
        self.previous_versions = [
            *self.previous_versions,
            {"content": self.content, "replaced_at": now.isoformat()},
        ]
        self.content = content
        self.edited = True
        self.edited_at = now

    def __repr__(self) -> str:
        """Return a debug representation including the role."""
        return f"<Message id={self.id!r} role={self.role.value!r}>"


__all__ = ["Message"]
