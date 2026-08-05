"""Request and response schemas for the AI chat module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.common.enums import MessageRole
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import ConversationTitle, MessageContent
from app.schemas.message import MessageResponse


class TokenUsageResponse(BaseSchema):
    """Tokens consumed by one exchange, or accumulated by a conversation."""

    prompt_tokens: int = Field(ge=0, description="Tokens consumed by the prompt.")
    completion_tokens: int = Field(ge=0, description="Tokens produced by the model.")
    total_tokens: int = Field(ge=0, description="Sum of both.")
    estimated: bool = Field(
        default=False,
        description="`true` when the provider reported no usage and it was approximated.",
    )


class ChatRequest(BaseSchema):
    """A message sent to the assistant.

    Omit `conversation_id` to start a new conversation; supply it to continue
    an existing one. Model parameters may be overridden per request, otherwise
    the configured defaults apply.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "examples": [
                {"message": "Explain database indexes in two sentences."},
                {
                    "message": "Now give me an example.",
                    "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
                },
            ]
        }
    }

    message: MessageContent = Field(description="The user's message.")
    conversation_id: UUID | None = Field(
        default=None, description="Conversation to continue; omit to start a new one."
    )
    model: str | None = Field(
        default=None, max_length=100, description="Model override for this request."
    )
    temperature: float | None = Field(
        default=None, ge=0.0, le=2.0, description="Sampling temperature override."
    )
    max_tokens: int | None = Field(
        default=None, gt=0, le=32_768, description="Completion length override."
    )
    title: ConversationTitle | None = Field(
        default=None,
        description="Title for a new conversation; derived from the message when omitted.",
    )


class ChatResponse(BaseSchema):
    """The assistant's reply, with the messages that were persisted."""

    conversation_id: UUID = Field(description="Conversation the exchange belongs to.")
    title: str = Field(description="Current conversation title.")
    message: MessageResponse = Field(description="The stored assistant reply.")
    user_message: MessageResponse = Field(description="The stored user message.")
    model: str = Field(description="Model that produced the reply.")
    usage: TokenUsageResponse = Field(description="Tokens consumed by this exchange.")
    finish_reason: str | None = Field(
        default=None, description="Why generation stopped, as reported by the provider."
    )
    latency_ms: float = Field(ge=0, description="Provider round-trip time in milliseconds.")
    created: bool = Field(description="Whether this request started a new conversation.")


class ConversationResponse(EntitySchema):
    """A conversation without its messages."""

    user_id: UUID = Field(description="Owner of the conversation.")
    title: str = Field(description="Human-readable conversation title.")
    model: str | None = Field(default=None, description="Model used most recently.")
    message_count: int = Field(default=0, ge=0, description="Number of stored messages.")
    usage: TokenUsageResponse = Field(description="Tokens accumulated by this conversation.")
    last_message_at: datetime | None = Field(
        default=None, description="Time of the most recent message, in UTC."
    )
    is_pinned: bool = Field(
        default=False, description="Whether the thread is pinned to the top of the sidebar."
    )
    is_archived: bool = Field(
        default=False, description="Whether the thread is archived and hidden from the list."
    )
    archived_at: datetime | None = Field(
        default=None, description="When the thread was archived, in UTC."
    )


class ConversationDetailResponse(ConversationResponse):
    """A conversation together with a page of its transcript."""

    messages: list[MessageResponse] = Field(
        default_factory=list, description="Messages in chronological order."
    )


class ConversationListResponse(BaseSchema):
    """A page of conversations, newest activity first."""

    items: list[ConversationResponse] = Field(
        default_factory=list, description="Conversations on this page."
    )
    total: int = Field(ge=0, description="Total number of conversations.")


class CreateConversationRequest(BaseSchema):
    """Payload accepted when opening an empty conversation."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"title": "Apartment search"}}
    }

    title: ConversationTitle | None = Field(
        default=None,
        description="Title for the thread; a placeholder is used when omitted.",
    )


class RenameConversationRequest(BaseSchema):
    """A new title for a conversation."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {"example": {"title": "Database indexing notes"}}
    }

    title: ConversationTitle = Field(description="The new title.")


class DeletionResult(BaseSchema):
    """How many conversations a delete removed."""

    deleted: int = Field(ge=0, description="Number of conversations deleted.")


class StreamStartEvent(BaseSchema):
    """First event of a stream, sent before any token."""

    event: Literal["start"] = "start"
    conversation_id: UUID = Field(description="Conversation the exchange belongs to.")
    title: str = Field(description="Current conversation title.")
    model: str = Field(description="Model producing the reply.")
    created: bool = Field(description="Whether this request started a new conversation.")
    user_message_id: UUID = Field(description="Identifier of the stored user message.")


class StreamDeltaEvent(BaseSchema):
    """One token, or group of tokens, produced by the model.

    Whitespace is significant here: a fragment is often just the space between
    two words, and the client reassembles the reply by concatenating them. The
    base schema's whitespace stripping is therefore switched off, otherwise the
    reply would arrive with its spacing removed.
    """

    model_config = BaseSchema.model_config | {"str_strip_whitespace": False}

    event: Literal["delta"] = "delta"
    content: str = Field(description="Text produced since the previous event.")


class StreamDoneEvent(BaseSchema):
    """Terminal event carrying the persisted reply and its usage."""

    event: Literal["done"] = "done"
    conversation_id: UUID = Field(description="Conversation the exchange belongs to.")
    message_id: UUID = Field(description="Identifier of the stored assistant reply.")
    model: str = Field(description="Model that produced the reply.")
    usage: TokenUsageResponse = Field(description="Tokens consumed by this exchange.")
    finish_reason: str | None = Field(default=None, description="Why generation stopped.")
    latency_ms: float = Field(ge=0, description="Provider round-trip time in milliseconds.")


class StreamErrorEvent(BaseSchema):
    """Terminal event describing a failure that occurred mid-stream."""

    event: Literal["error"] = "error"
    code: str = Field(description="Machine-readable error code.")
    message: str = Field(description="Human-readable error message.")


class ChatStreamEvent(BaseSchema):
    """Documentation-only union of the events a stream may emit.

    The endpoint responds with `text/event-stream`, not JSON, so this model
    exists to describe the payload of each `data:` line in the schema rather
    than to be returned directly.
    """

    event: Literal["start", "delta", "done", "error"] = Field(
        description="Which event this line carries."
    )
    content: str | None = Field(default=None, description="Present on `delta` events.")
    conversation_id: UUID | None = Field(
        default=None, description="Present on `start` and `done` events."
    )
    message_id: UUID | None = Field(default=None, description="Present on `done` events.")
    model: str | None = Field(default=None, description="Present on `start` and `done` events.")
    usage: TokenUsageResponse | None = Field(default=None, description="Present on `done` events.")
    code: str | None = Field(default=None, description="Present on `error` events.")
    message: str | None = Field(default=None, description="Present on `error` events.")


class UsageSummaryResponse(BaseSchema):
    """What an account has consumed from the AI provider.

    ``estimated_cost`` is exactly that. It is computed from configured
    per-million-token rates, which change without notice, and the provider's
    own invoice is the only authority.
    """

    prompt_tokens: int = Field(ge=0, description="Tokens consumed by prompts.")
    completion_tokens: int = Field(ge=0, description="Tokens produced by the model.")
    total_tokens: int = Field(ge=0, description="Both combined.")
    requests: int = Field(ge=0, description="Completions run.")
    estimated_cost: float = Field(ge=0, description="Estimated cost in USD.")
    by_model: dict[str, int] = Field(
        default_factory=dict, description="Total tokens per model, heaviest first."
    )


class ConversationStats(BaseSchema):
    """Aggregate chat usage for the signed-in account."""

    conversations: int = Field(ge=0, description="Number of conversations.")
    messages: int = Field(ge=0, description="Number of stored messages.")
    total_tokens: int = Field(ge=0, description="Tokens consumed across all conversations.")
    by_role: dict[MessageRole, int] = Field(
        default_factory=dict, description="Message count per role."
    )
    archived: int = Field(default=0, ge=0, description="Conversations archived.")
    pinned: int = Field(default=0, ge=0, description="Conversations pinned.")


class ConversationStateRequest(BaseSchema):
    """Whether a conversation should be pinned."""

    pinned: bool = Field(description="Whether the thread should be pinned to the top.")


__all__ = [
    "ChatRequest",
    "ChatResponse",
    "ChatStreamEvent",
    "ConversationDetailResponse",
    "ConversationListResponse",
    "ConversationResponse",
    "ConversationStateRequest",
    "ConversationStats",
    "CreateConversationRequest",
    "DeletionResult",
    "RenameConversationRequest",
    "StreamDeltaEvent",
    "StreamDoneEvent",
    "StreamErrorEvent",
    "StreamStartEvent",
    "TokenUsageResponse",
    "UsageSummaryResponse",
]
