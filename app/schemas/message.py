"""Schemas for the message aggregate."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field

from app.common.enums import MessageRole
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import MessageContent, TokenCount


class MessageBase(BaseSchema):
    """Fields shared by the message input schemas."""

    role: MessageRole = Field(description="Author of the message.")
    content: MessageContent
    token_count: TokenCount = Field(default=0)


class MessageCreate(MessageBase):
    """Payload accepted when appending a message to a conversation."""

    conversation_id: UUID = Field(description="Conversation the message belongs to.")


class MessageCreateInternal(MessageCreate):
    """Repository-facing creation payload."""


class MessageBulkCreate(BaseSchema):
    """Payload accepted when appending several messages at once."""

    conversation_id: UUID = Field(description="Conversation the messages belong to.")
    messages: list[MessageBase] = Field(
        min_length=1, description="Messages to append, in chronological order."
    )


class MessageUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    content: MessageContent | None = None
    token_count: TokenCount | None = None


class MessageResponse(EntitySchema):
    """Public representation of a message.

    Content is returned exactly as stored: an assistant reply may open or close
    with a fenced code block, where leading and trailing whitespace is part of
    the message rather than noise to trim.
    """

    model_config = EntitySchema.model_config | {"str_strip_whitespace": False}

    conversation_id: UUID = Field(description="Conversation the message belongs to.")
    role: MessageRole = Field(description="Author of the message.")
    content: str = Field(description="Message body.")
    token_count: int = Field(ge=0, description="Tokens attributed to the message.")


class MessageInternal(MessageResponse):
    """Full row representation used between layers."""


__all__ = [
    "MessageBase",
    "MessageBulkCreate",
    "MessageCreate",
    "MessageCreateInternal",
    "MessageInternal",
    "MessageResponse",
    "MessageUpdate",
]
