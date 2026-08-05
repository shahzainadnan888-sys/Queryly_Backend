"""Per-exchange model usage and cost accounting.

:class:`~app.models.conversation.Conversation` already carries running totals,
which is what the sidebar and the dashboard read. This table is the ledger
behind them: one immutable row per completion, carrying the model that served
it and what it cost, so usage can be attributed after the fact — per model, per
day, per account — which a running total cannot answer.

Deleting a conversation therefore does **not** delete its usage. The rows are
detached (``ON DELETE SET NULL``) rather than removed, because a customer
tidying their sidebar must not rewrite what the platform was billed for.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.constants import COST_PRECISION, COST_SCALE, MODEL_NAME_MAX_LENGTH
from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.conversation import Conversation
    from app.models.user import User


class AIUsage(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """What one completion consumed and what it is estimated to have cost."""

    __tablename__ = "ai_usage"

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Account the completion is billed to.",
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
        index=True,
        doc="Conversation the completion belonged to; ``NULL`` once it is deleted.",
    )
    model: Mapped[str] = mapped_column(
        String(MODEL_NAME_MAX_LENGTH),
        nullable=False,
        index=True,
        doc="Model that served the completion.",
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Tokens consumed by the prompt.",
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Tokens produced by the model.",
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Prompt and completion tokens combined.",
    )
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(precision=COST_PRECISION, scale=COST_SCALE),
        nullable=False,
        default=Decimal("0"),
        server_default="0",
        doc="Estimated cost in USD, from the configured per-million-token rates.",
    )
    latency_ms: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
        doc="How long the provider took to answer, in milliseconds.",
    )

    user: Mapped[User] = relationship(back_populates="ai_usage", lazy="raise")
    conversation: Mapped[Conversation | None] = relationship(
        back_populates="ai_usage", lazy="raise"
    )

    __table_args__ = (
        CheckConstraint("prompt_tokens >= 0", name="prompt_tokens_non_negative"),
        CheckConstraint("completion_tokens >= 0", name="completion_tokens_non_negative"),
        CheckConstraint("total_tokens >= 0", name="total_tokens_non_negative"),
        CheckConstraint("estimated_cost >= 0", name="estimated_cost_non_negative"),
        CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="latency_non_negative",
        ),
        # "What did this account spend, over this period" is the question the
        # ledger exists to answer, and it is always scoped to one account.
        Index("ix_ai_usage_user_created", "user_id", "created_at"),
        Index("ix_ai_usage_model_created", "model", "created_at"),
    )

    def __repr__(self) -> str:
        """Return a debug representation including the model and token count."""
        return f"<AIUsage id={self.id!r} model={self.model!r} tokens={self.total_tokens!r}>"


__all__ = ["AIUsage"]
