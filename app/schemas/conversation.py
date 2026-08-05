"""Schemas for the conversation aggregate."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field

from app.core.constants import DEFAULT_CONVERSATION_TITLE
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import ConversationTitle
from app.schemas.message import MessageResponse


class ConversationBase(BaseSchema):
    """Fields shared by the conversation input schemas."""

    title: ConversationTitle = Field(
        default=DEFAULT_CONVERSATION_TITLE, description="Human-readable conversation title."
    )


class ConversationCreate(ConversationBase):
    """Payload accepted when starting a conversation."""

    user_id: UUID = Field(description="Owner of the conversation.")


class ConversationCreateInternal(ConversationCreate):
    """Repository-facing creation payload."""


class ConversationUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    title: ConversationTitle | None = None


class ConversationResponse(EntitySchema):
    """Public representation of a conversation."""

    user_id: UUID = Field(description="Owner of the conversation.")
    title: str = Field(description="Human-readable conversation title.")
    message_count: int | None = Field(
        default=None, ge=0, description="Number of messages, when the caller asked for it."
    )


class ConversationWithMessages(ConversationResponse):
    """A conversation together with its full transcript."""

    messages: list[MessageResponse] = Field(
        default_factory=list, description="Messages in chronological order."
    )


class ConversationInternal(ConversationResponse):
    """Full row representation used between layers."""


__all__ = [
    "ConversationBase",
    "ConversationCreate",
    "ConversationCreateInternal",
    "ConversationInternal",
    "ConversationResponse",
    "ConversationUpdate",
    "ConversationWithMessages",
]
