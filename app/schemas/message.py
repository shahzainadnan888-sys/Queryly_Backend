"""Schemas for the message aggregate."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.common.enums import MessageRole
from app.core.constants import ACTION_URL_MAX_LENGTH, FILENAME_MAX_LENGTH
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


class AttachmentMetadata(BaseSchema):
    """Descriptor of a file carried by a message.

    Metadata only — the bytes live in the file store and are referenced by
    ``url``. Nothing here is processed; it exists so a client can render an
    attachment without fetching it first.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "filename": "floor-plan.png",
                "size_bytes": 248_130,
                "mime_type": "image/png",
                "url": "/media/attachments/8f3a21c4.png",
                "width": 1600,
                "height": 1200,
            }
        }
    }

    filename: str = Field(max_length=FILENAME_MAX_LENGTH, description="Original filename.")
    size_bytes: int = Field(ge=0, description="Size of the stored file in bytes.")
    mime_type: str = Field(max_length=128, description="Content type of the stored file.")
    url: str = Field(max_length=ACTION_URL_MAX_LENGTH, description="Where the file is served.")
    width: int | None = Field(default=None, ge=0, description="Image width in pixels.")
    height: int | None = Field(default=None, ge=0, description="Image height in pixels.")


class MessageRevision(BaseSchema):
    """A body this message used to carry, before it was edited."""

    content: str = Field(description="What the message said.")
    replaced_at: str = Field(description="When it was replaced, as an ISO-8601 instant.")


class MessageResponse(EntitySchema):
    """Public representation of a message.

    Content is returned exactly as stored: an assistant reply may open or close
    with a fenced code block, where leading and trailing whitespace is part of
    the message rather than noise to trim.
    """

    model_config = EntitySchema.model_config | {"str_strip_whitespace": False}

    conversation_id: UUID = Field(description="Conversation the message belongs to.")
    role: MessageRole = Field(description="Author of the message.")
    content: str = Field(description="Message body, as Markdown.")
    token_count: int = Field(ge=0, description="Tokens attributed to the message.")
    model: str | None = Field(
        default=None, description="Model that produced it; `null` on a user message."
    )
    latency_ms: int | None = Field(
        default=None, ge=0, description="How long the provider took, in milliseconds."
    )
    attachments: list[AttachmentMetadata] = Field(
        default_factory=list, description="Files carried by the message."
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias="payload",
        serialization_alias="metadata",
        description="Structured context about the turn.",
    )
    edited: bool = Field(
        default=False, description="Whether the body has changed since it was written."
    )
    edited_at: datetime | None = Field(default=None, description="When it was last edited, in UTC.")
    previous_versions: list[MessageRevision] = Field(
        default_factory=list,
        description=(
            "Bodies this message used to carry, oldest first. Editing keeps "
            "what was originally said rather than overwriting it."
        ),
    )
    superseded_by_id: UUID | None = Field(
        default=None,
        description=(
            "The reply that replaced this one when it was regenerated. A "
            "client shows the newest generation and can offer the earlier "
            "attempts behind it."
        ),
    )


class MessageInternal(MessageResponse):
    """Full row representation used between layers."""


class EditMessageRequest(BaseSchema):
    """Payload accepted when rewriting a message."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {"content": "Actually, make that a 4-bedroom house in Lahore."}
        }
    }

    content: MessageContent = Field(description="The new body.")
    model: str | None = Field(default=None, description="Model override for the new reply.")
    temperature: float | None = Field(
        default=None, ge=0.0, le=2.0, description="Sampling temperature for the new reply."
    )
    max_tokens: int | None = Field(
        default=None, gt=0, le=32_768, description="Cap on the new reply's length."
    )


class RegenerateRequest(BaseSchema):
    """Payload accepted when asking for a different reply."""

    model: str | None = Field(default=None, description="Model override for the new reply.")
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description=(
            "Sampling temperature. Raise it to get a genuinely different "
            "answer; at zero the model will mostly repeat itself."
        ),
    )
    max_tokens: int | None = Field(
        default=None, gt=0, le=32_768, description="Cap on the new reply's length."
    )


class MessageSearchHit(BaseSchema):
    """One message matching a search, with the thread it belongs to."""

    message: MessageResponse = Field(description="The matching message.")
    conversation_id: UUID = Field(description="Thread it belongs to.")
    conversation_title: str = Field(description="Title of that thread.")


__all__ = [
    "AttachmentMetadata",
    "EditMessageRequest",
    "MessageBase",
    "MessageBulkCreate",
    "MessageCreate",
    "MessageCreateInternal",
    "MessageInternal",
    "MessageResponse",
    "MessageRevision",
    "MessageSearchHit",
    "MessageUpdate",
    "RegenerateRequest",
]
