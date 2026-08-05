"""Request and response schemas for the web-search module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.common.enums import SearchType
from app.schemas.chat import TokenUsageResponse
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import SearchQuery
from app.schemas.location import BusinessResult, Coordinates, PlaceIntent
from app.schemas.message import MessageResponse


class SearchResult(BaseSchema):
    """One source the answer may draw on.

    Ranking scores are attached after retrieval; ``rank_score`` is what the
    final ordering is based on, and it blends the other three.
    """

    model_config = BaseSchema.model_config | {"str_strip_whitespace": False}

    title: str = Field(description="Title of the page.")
    url: str = Field(description="Canonical URL of the page.")
    domain: str = Field(description="Host the page was published on.")
    snippet: str = Field(default="", description="Extract of the page relevant to the query.")
    published_at: datetime | None = Field(
        default=None, description="Publication time in UTC, when the provider reports one."
    )
    relevance: float = Field(default=0.0, ge=0.0, le=1.0, description="Provider's relevance score.")
    freshness: float = Field(
        default=0.0, ge=0.0, le=1.0, description="How recent the page is, scored 0-1."
    )
    authority: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Reputation of the domain, scored 0-1."
    )
    rank_score: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Blended score the ordering is based on."
    )
    provider: str = Field(default="tavily", description="Provider that returned the result.")


class SearchDecision(BaseSchema):
    """Why the assistant did, or did not, search the web."""

    needs_search: bool = Field(description="Whether the message required live information.")
    category: SearchType = Field(
        default=SearchType.WEB, description="Topic the query was classified into."
    )
    query: str = Field(description="The query that was, or would have been, searched.")
    reason: str = Field(description="Short explanation of the decision.")
    confidence: float = Field(
        default=0.0, ge=0.0, le=1.0, description="How sure the classifier was."
    )
    decided_by: Literal["rule", "model", "override"] = Field(
        description="Whether a rule, the classifier, or the caller decided."
    )


class SearchRequest(BaseSchema):
    """A message that may or may not need the web to answer.

    The assistant decides for itself: `Hi` is answered directly, `current
    Bitcoin price` is searched first. Set `force_search` to skip the decision,
    or `search_enabled=false` to forbid searching for this request.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "examples": [
                {"message": "What is the current Bitcoin price?"},
                {"message": "Hi there"},
                {
                    "message": "Any news since we last spoke?",
                    "conversation_id": "6f1c9a2e-1f4b-4a2c-9c3d-8b7a5e2f1d90",
                },
            ]
        }
    }

    message: SearchQuery = Field(description="The user's message.")
    conversation_id: UUID | None = Field(
        default=None, description="Conversation to continue; omit to start a new one."
    )
    force_search: bool = Field(
        default=False, description="Search without asking the classifier first."
    )
    search_enabled: bool = Field(
        default=True, description="Set to `false` to answer without ever searching."
    )
    places_enabled: bool = Field(
        default=True,
        description="Set to `false` to answer without ever looking for nearby places.",
    )
    latitude: float | None = Field(
        default=None, ge=-90, le=90, description="Where the user is, for nearby searches."
    )
    longitude: float | None = Field(
        default=None, ge=-180, le=180, description="Where the user is, for nearby searches."
    )
    category: SearchType | None = Field(
        default=None, description="Force a topical category instead of classifying one."
    )
    max_results: int | None = Field(
        default=None, ge=1, le=20, description="Number of sources to retrieve."
    )
    model: str | None = Field(
        default=None, max_length=100, description="Model override for the answer."
    )


class SearchResponse(BaseSchema):
    """A grounded answer, with the sources it was written from."""

    conversation_id: UUID = Field(description="Conversation the exchange belongs to.")
    title: str = Field(description="Current conversation title.")
    answer: str = Field(description="The assistant's answer, with a `Sources:` list when searched.")
    message: MessageResponse = Field(description="The stored assistant reply.")
    user_message: MessageResponse = Field(description="The stored user message.")
    decision: SearchDecision = Field(description="Why the web was, or was not, consulted.")
    results: list[SearchResult] = Field(
        default_factory=list, description="Ranked sources the answer drew on."
    )
    provider: str | None = Field(
        default=None, description="Search provider that supplied the sources."
    )
    cached: bool = Field(default=False, description="Whether the sources came from the cache.")
    search_duration_ms: float = Field(
        default=0.0, ge=0, description="Time spent searching, in milliseconds."
    )
    model: str = Field(description="Model that produced the answer.")
    usage: TokenUsageResponse = Field(description="Tokens consumed by the answer.")
    latency_ms: float = Field(ge=0, description="Total time to produce the answer.")
    created: bool = Field(description="Whether this request started a new conversation.")

    place_intent: PlaceIntent | None = Field(
        default=None, description="Whether the message asked for a nearby place."
    )
    places: list[BusinessResult] = Field(
        default_factory=list, description="Nearby places the answer drew on."
    )
    center: Coordinates | None = Field(
        default=None, description="Point the nearby search was centred on."
    )
    location_required: bool = Field(
        default=False,
        description=(
            "`true` when the message needs a nearby place but no location is "
            "known; the client should ask for one and retry with coordinates."
        ),
    )


class SearchHistoryResponse(EntitySchema):
    """One recorded search."""

    user_id: UUID = Field(description="User who issued the query.")
    conversation_id: UUID | None = Field(
        default=None, description="Conversation the search belonged to."
    )
    query: str = Field(description="The query that was searched.")
    search_type: SearchType = Field(description="Category the query was classified into.")
    provider: str | None = Field(default=None, description="Provider that answered.")
    result_count: int = Field(ge=0, description="Number of sources kept after ranking.")
    duration_ms: int = Field(ge=0, description="How long the search took, in milliseconds.")
    cached: bool = Field(description="Whether the results came from the cache.")


class SearchHistoryStats(BaseSchema):
    """Aggregate search activity for the signed-in account."""

    total: int = Field(ge=0, description="Total number of recorded searches.")
    cached: int = Field(ge=0, description="How many were served from the cache.")
    by_type: dict[SearchType, int] = Field(
        default_factory=dict, description="Search count per category."
    )
    top_queries: list[str] = Field(
        default_factory=list, description="Most frequently issued queries."
    )


class SearchDeletionResult(BaseSchema):
    """How many history entries a delete removed."""

    deleted: int = Field(ge=0, description="Number of entries deleted.")


class SearchStreamEvent(BaseSchema):
    """Documentation-only union of the events a search stream may emit.

    The endpoint responds with `text/event-stream`, so this model describes the
    payload of each `data:` line rather than being returned directly.
    """

    event: Literal["decision", "sources", "start", "delta", "done", "error"] = Field(
        description="Which event this line carries."
    )
    decision: SearchDecision | None = Field(
        default=None, description="Present on `decision` events."
    )
    results: list[SearchResult] | None = Field(
        default=None, description="Present on `sources` events."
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


class SourcesEvent(BaseSchema):
    """Streaming event announcing the sources the answer will use."""

    event: Literal["sources"] = "sources"
    results: list[SearchResult] = Field(
        default_factory=list, description="Ranked sources, best first."
    )
    provider: str | None = Field(default=None, description="Provider that supplied them.")
    cached: bool = Field(default=False, description="Whether they came from the cache.")
    duration_ms: float = Field(default=0.0, ge=0, description="Time spent searching.")


class DecisionEvent(BaseSchema):
    """Streaming event announcing the search decision."""

    event: Literal["decision"] = "decision"
    decision: SearchDecision = Field(description="Why the web was, or was not, consulted.")


__all__ = [
    "DecisionEvent",
    "SearchDecision",
    "SearchDeletionResult",
    "SearchHistoryResponse",
    "SearchHistoryStats",
    "SearchRequest",
    "SearchResponse",
    "SearchResult",
    "SearchStreamEvent",
    "SourcesEvent",
]
