"""Chat message model."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, Text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.common.enums import MessageRole
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.mixins import enum_column

if TYPE_CHECKING:
    from app.models.conversation import Conversation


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
        doc="Message body.",
    )
    token_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Number of model tokens attributed to this message.",
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages", lazy="raise")

    __table_args__ = (
        CheckConstraint("token_count >= 0", name="token_count_non_negative"),
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
        Index("ix_messages_created_at", "created_at"),
        Index("ix_messages_role", "role"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the role."""
        return f"<Message id={self.id!r} role={self.role.value!r}>"


__all__ = ["Message"]
