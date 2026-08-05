"""Contracts for the user dashboard."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.common import BaseSchema


class ChatSummary(BaseSchema):
    """How much the user has chatted."""

    total: int = Field(ge=0, description="Conversations owned.")
    archived: int = Field(ge=0, description="Conversations archived.")
    pinned: int = Field(ge=0, description="Conversations pinned.")
    messages: int = Field(ge=0, description="Messages in those conversations, both roles.")
    messages_sent: int = Field(ge=0, description="Messages the user wrote.")


class SearchUsageSummary(BaseSchema):
    """How much the user has searched."""

    total: int = Field(ge=0, description="Searches recorded.")
    web: int = Field(ge=0, description="Web searches.")
    map: int = Field(ge=0, description="Nearby and map searches.")
    cached: int = Field(ge=0, description="Searches answered from the cache.")
    cache_hit_rate: float = Field(
        ge=0, le=1, description="Share of the user's searches that avoided an upstream call."
    )
    by_type: dict[str, int] = Field(default_factory=dict, description="Counts per search type.")


class FavoriteSummary(BaseSchema):
    """What the user has saved."""

    total: int = Field(ge=0, description="Bookmarks held.")
    by_type: dict[str, int] = Field(default_factory=dict, description="Counts per category.")


class AIUsageSummary(BaseSchema):
    """What the user has spent on the model."""

    total_tokens: int = Field(ge=0, description="Tokens billed across every conversation.")
    conversations: int = Field(ge=0, description="Conversations those tokens were spent in.")
    average_tokens_per_conversation: float = Field(
        ge=0, description="Mean tokens per conversation."
    )


class ActivityEntry(BaseSchema):
    """One thing the user did."""

    kind: Literal["conversation", "search"] = Field(description="What kind of activity this was.")
    title: str = Field(description="Conversation title, or the query that was searched.")
    reference: str = Field(description="Identifier of the underlying record.")
    occurred_at: datetime = Field(description="When it happened, in UTC.")
    details: dict[str, Any] = Field(
        default_factory=dict, description="Extra context, which varies by kind."
    )


class DashboardSummary(BaseSchema):
    """Everything the dashboard shows, in one payload."""

    chats: ChatSummary = Field(description="Chat activity.")
    searches: SearchUsageSummary = Field(description="Search activity.")
    favorites: FavoriteSummary = Field(description="Saved items.")
    ai_usage: AIUsageSummary = Field(description="Model usage.")
    recent_activity: list[ActivityEntry] = Field(
        default_factory=list,
        description="The most recent conversations and searches, newest first.",
    )
    since: datetime = Field(description="Start of the recent window, in UTC.")
    generated_at: datetime = Field(description="When the summary was built, in UTC.")


__all__ = [
    "AIUsageSummary",
    "ActivityEntry",
    "ChatSummary",
    "DashboardSummary",
    "FavoriteSummary",
    "SearchUsageSummary",
]
