"""Chat conversation model."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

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
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import (
    CONVERSATION_TITLE_MAX_LENGTH,
    DEFAULT_CONVERSATION_TITLE,
    MODEL_NAME_MAX_LENGTH,
)
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.ai_usage import AIUsage
    from app.models.message import Message
    from app.models.user import User


class Conversation(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """A chat thread owned by a user and holding an ordered set of messages."""

    __tablename__ = "conversations"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Owner of the conversation.",
    )
    title: Mapped[str] = mapped_column(
        String(CONVERSATION_TITLE_MAX_LENGTH),
        nullable=False,
        default=DEFAULT_CONVERSATION_TITLE,
        server_default=DEFAULT_CONVERSATION_TITLE,
        doc="Human-readable conversation title.",
    )

    model: Mapped[str | None] = mapped_column(
        String(MODEL_NAME_MAX_LENGTH),
        nullable=True,
        default=None,
        doc="Model that produced the most recent assistant reply.",
    )
    system_prompt: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
        doc=(
            "Instructions prepended to every completion in this thread. "
            "``NULL`` follows the deployment default, so changing that default "
            "reaches existing threads rather than freezing a copy into each."
        ),
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Cumulative prompt tokens billed to this conversation.",
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Cumulative completion tokens billed to this conversation.",
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Cumulative total tokens billed to this conversation.",
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="Time of the most recent message, used to order the sidebar.",
    )
    is_pinned: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the thread is pinned to the top of the sidebar.",
    )
    is_archived: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Whether the thread is archived and hidden from the default list.",
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
        doc="When the thread was archived, in UTC.",
    )

    user: Mapped[User] = relationship(back_populates="conversations", lazy="raise")
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.created_at",
        lazy="raise",
    )
    # No cascade: the usage ledger outlives the thread it was spent on, and the
    # foreign key detaches the rows (``ON DELETE SET NULL``) instead.
    ai_usage: Mapped[list[AIUsage]] = relationship(
        back_populates="conversation",
        passive_deletes=True,
        lazy="raise",
    )

    __table_args__ = (
        CheckConstraint("char_length(trim(title)) > 0", name="title_not_blank"),
        CheckConstraint("prompt_tokens >= 0", name="prompt_tokens_non_negative"),
        CheckConstraint("completion_tokens >= 0", name="completion_tokens_non_negative"),
        CheckConstraint("total_tokens >= 0", name="total_tokens_non_negative"),
        Index("ix_conversations_user_id_created_at", "user_id", "created_at"),
        Index("ix_conversations_user_id_updated_at", "user_id", "updated_at"),
        Index("ix_conversations_created_at", "created_at"),
        Index("ix_conversations_user_id_last_message_at", "user_id", "last_message_at"),
        # The sidebar reads pinned-first, unarchived threads for one user; the
        # composite index lets that page come straight off the index.
        Index(
            "ix_conversations_user_id_archived_pinned",
            "user_id",
            "is_archived",
            "is_pinned",
            "last_message_at",
        ),
    )

    def record_usage(
        self, *, prompt_tokens: int, completion_tokens: int, model: str | None = None
    ) -> None:
        """Add one exchange's token usage to the conversation totals.

        Args:
            prompt_tokens: Tokens consumed by the prompt.
            completion_tokens: Tokens produced by the model.
            model: Model that produced the reply, recorded as the latest one.
        """
        self.prompt_tokens += max(prompt_tokens, 0)
        self.completion_tokens += max(completion_tokens, 0)
        self.total_tokens = self.prompt_tokens + self.completion_tokens
        if model:
            self.model = model

    def __repr__(self) -> str:
        """Return a debug representation including the owner."""
        return f"<Conversation id={self.id!r} user_id={self.user_id!r}>"


__all__ = ["Conversation"]
