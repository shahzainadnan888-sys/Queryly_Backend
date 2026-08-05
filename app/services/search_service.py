"""The web-search pipeline.

Runs one message end to end:

    message → decide → (cache → provider → rank) → grounded answer → history

Each stage is a service of its own; this one sequences them and owns the
decisions that span stages — when to skip the search entirely, what to do when
the provider fails mid-pipeline, and what gets recorded afterwards.

The answer itself is produced by :class:`~app.services.chat_service.ChatService`,
so a searched turn and an ordinary chat turn are persisted identically: same
conversations, same messages, same token accounting. The only difference is that
the system prompt carries the retrieved sources.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime

from app.common.enums import MessageRole
from app.core.config import Settings
from app.core.exceptions import QuerylyError
from app.models.search_history import SearchHistory
from app.models.user import User
from app.repositories.search_history_repository import SearchHistoryRepository
from app.schemas.chat import ChatRequest, TokenUsageResponse
from app.schemas.location import (
    Coordinates,
    LocationRequiredEvent,
    NearbyResponse,
    PlaceIntent,
    PlacesEvent,
)
from app.schemas.message import MessageResponse
from app.schemas.pagination import Page, PaginationParams
from app.schemas.search import (
    DecisionEvent,
    SearchDecision,
    SearchHistoryResponse,
    SearchHistoryStats,
    SearchRequest,
    SearchResponse,
    SearchResult,
    SourcesEvent,
)
from app.services.base import BaseService
from app.services.chat_service import ChatService, StreamEvent
from app.services.history_service import WEB_SEARCH_TYPES, HistoryService
from app.services.location_service import LocationService
from app.services.place_intent_service import PlaceIntentService
from app.services.prompts import PromptContext
from app.services.search_cache_service import SearchCacheService
from app.services.search_decision_service import SearchDecisionService
from app.services.search_ranking_service import SearchRankingService
from app.services.tavily_service import TavilyService
from app.utils.datetime_utils import utc_now

#: Identifier used where a response must name a row that was never written.
_NIL_UUID: uuid.UUID = uuid.UUID(int=0)

#: Events the streaming pipeline emits, in order.
type SearchStreamEvent = (
    DecisionEvent | SourcesEvent | PlacesEvent | LocationRequiredEvent | StreamEvent
)


@dataclass(slots=True)
class SearchOutcome:
    """What one retrieval produced.

    Attributes:
        results: Ranked sources, best first.
        provider: Provider that answered, when one was called.
        cached: Whether the results came from the cache.
        duration_ms: Wall-clock time the retrieval took.
        failed: Whether the provider errored, in which case the turn continues
            ungrounded rather than failing.
    """

    results: list[SearchResult] = field(default_factory=list)
    provider: str | None = None
    cached: bool = False
    duration_ms: float = 0.0
    failed: bool = False

    @property
    def grounded(self) -> bool:
        """Whether anything was retrieved to ground the answer in."""
        return bool(self.results)


class SearchService(BaseService):
    """Decides, searches, ranks, answers and records."""

    def __init__(
        self,
        *,
        chat: ChatService,
        decisions: SearchDecisionService,
        provider: TavilyService,
        ranking: SearchRankingService,
        search_cache: SearchCacheService,
        history: SearchHistoryRepository,
        places: PlaceIntentService | None = None,
        location: LocationService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to the stages of the pipeline.

        Args:
            chat: Produces the answer and persists the conversation.
            decisions: Decides whether the web is needed.
            provider: The search provider client.
            ranking: Scores and de-duplicates results.
            search_cache: Caches results and collapses duplicate requests. Named
                to avoid shadowing :attr:`BaseService.cache`, which is the raw
                Redis client.
            history: Records what was searched.
            places: Decides whether a message wants a nearby place. Optional so
                that a deployment without maps keeps a working search pipeline.
            location: Runs the nearby search and holds the user's location.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=history.session, config=config)
        self.chat = chat
        self.decisions = decisions
        self.provider = provider
        self.ranking = ranking
        self.search_cache = search_cache
        self.history = history
        self.places = places
        self.location = location

    # ------------------------------------------------------------------
    # Blocking pipeline
    # ------------------------------------------------------------------
    async def answer(self, user: User, request: SearchRequest) -> SearchResponse:
        """Answer a message, consulting the web only if it needs it.

        Args:
            user: The signed-in account.
            request: The validated search request.

        Returns:
            The answer, the decision behind it and the sources it used.

        Raises:
            AIUnavailableError: If no AI provider is configured.
            ConversationNotFoundError: If a named conversation is unreachable.
            AITimeoutError: If the model did not answer in time.
            AIRateLimitError: If the model's rate limit was hit.
            AIProviderError: If the model rejected or failed the request.
        """
        started = time.perf_counter()

        intent, nearby, needs_location = await self.consider_places(user, request)
        if needs_location:
            return self._ask_for_location(request, intent, started)

        decision = (
            await self._decide(request)
            if not intent.needs_places
            else SearchDecision(
                needs_search=False,
                query=request.message,
                reason="Answered from nearby places instead.",
                confidence=0.9,
                decided_by="rule",
            )
        )
        outcome = await self.retrieve(decision, max_results=request.max_results)

        reply = await self.chat.send(
            user,
            self._chat_request(request),
            context=self._prompt_context(user, outcome, nearby),
        )
        await self._record(user, decision, outcome, conversation_id=reply.conversation_id)

        self.log.info(
            "Search turn done (searched={}, cached={}, sources={}, total={:.0f}ms)",
            decision.needs_search,
            outcome.cached,
            len(outcome.results),
            (time.perf_counter() - started) * 1000,
        )
        return SearchResponse(
            conversation_id=reply.conversation_id,
            title=reply.title,
            answer=reply.message.content,
            message=reply.message,
            user_message=reply.user_message,
            decision=decision,
            results=outcome.results,
            provider=outcome.provider or (nearby.provider if nearby else None),
            cached=outcome.cached or bool(nearby and nearby.cached),
            search_duration_ms=outcome.duration_ms or (nearby.duration_ms if nearby else 0.0),
            model=reply.model,
            usage=reply.usage,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            created=reply.created,
            place_intent=intent,
            places=nearby.results if nearby else [],
            center=nearby.center if nearby else None,
        )

    # ------------------------------------------------------------------
    # Streamed pipeline
    # ------------------------------------------------------------------
    async def stream(self, user: User, request: SearchRequest) -> AsyncIterator[SearchStreamEvent]:
        """Answer a message as a stream, announcing the decision and sources first.

        The client learns what is happening before the first token: whether a
        search is running, and which sources the answer will be written from.

        Args:
            user: The signed-in account.
            request: The validated search request.

        Yields:
            A ``decision`` event, a ``sources`` event when the web was consulted,
            then the chat stream's own ``start``/``delta``/``done`` events.
        """
        intent, nearby, needs_location = await self.consider_places(user, request)
        if needs_location:
            yield LocationRequiredEvent(
                category=intent.category, message=self._location_prompt(intent)
            )
            return

        if intent.needs_places:
            yield PlacesEvent(
                category=intent.category,
                center=nearby.center if nearby else None,
                results=nearby.results if nearby else [],
                provider=nearby.provider if nearby else None,
                cached=bool(nearby and nearby.cached),
                duration_ms=nearby.duration_ms if nearby else 0.0,
            )
            decision = SearchDecision(
                needs_search=False,
                query=request.message,
                reason="Answered from nearby places instead.",
                confidence=0.9,
                decided_by="rule",
            )
            outcome = SearchOutcome()
        else:
            decision = await self._decide(request)
            outcome = await self.retrieve(decision, max_results=request.max_results)

        yield DecisionEvent(decision=decision)
        if decision.needs_search:
            yield SourcesEvent(
                results=outcome.results,
                provider=outcome.provider,
                cached=outcome.cached,
                duration_ms=outcome.duration_ms,
            )

        conversation_id: uuid.UUID | None = None
        async for event in self.chat.stream(
            user,
            self._chat_request(request),
            context=self._prompt_context(user, outcome, nearby),
        ):
            conversation_id = getattr(event, "conversation_id", None) or conversation_id
            yield event

        await self._record(user, decision, outcome, conversation_id=conversation_id)

    # ------------------------------------------------------------------
    # Places
    # ------------------------------------------------------------------
    async def consider_places(
        self, user: User, request: SearchRequest
    ) -> tuple[PlaceIntent, NearbyResponse | None, bool]:
        """Decide whether a message wants a nearby place, and find some if so.

        This is the stage that turns "my sink is leaking" into a list of
        plumbers. It runs before the web-search stage because the two answer
        different questions, and a message that wants somewhere to go is not
        better served by articles about it.

        Args:
            user: The signed-in account.
            request: The validated search request.

        Returns:
            The intent, the places found, and whether the caller must be asked
            for a location before anything can be found.
        """
        if self.places is None or self.location is None:
            return _no_place_intent("Maps are not configured."), None, False

        intent = await self.places.detect(request.message, enabled=request.places_enabled)
        if not intent.needs_places or intent.category is None:
            return intent, None, False

        center = await self._resolve_center(user, request)
        if center is None:
            self.log.info(
                "Place request needs a location the backend does not have (category={})",
                intent.category.value,
            )
            return intent, None, True

        nearby = await self.location.nearby.find_or_none(
            intent.category,
            latitude=center.latitude,
            longitude=center.longitude,
            radius_meters=intent.radius_meters,
            limit=self.settings.NEARBY_PROMPT_RESULTS,
        )

        if nearby is not None:
            await self.location.record_search(
                user,
                query=intent.category.label,
                category=intent.category,
                center=nearby.center,
                radius_meters=nearby.radius_meters,
                provider=nearby.provider,
                result_count=nearby.total,
                duration_ms=int(nearby.duration_ms),
                cached=nearby.cached,
            )
        return intent, nearby, False

    async def _resolve_center(self, user: User, request: SearchRequest) -> Coordinates | None:
        """Work out where to search from, remembering coordinates the caller sends.

        Args:
            user: The signed-in account.
            request: The validated search request.

        Returns:
            The point to search around, or ``None`` when none is known.
        """
        if self.location is None:
            return None

        if request.latitude is not None and request.longitude is not None:
            await self.location.remember_location(user, request.latitude, request.longitude)
            return Coordinates(latitude=request.latitude, longitude=request.longitude)

        return await self.location.resolve_user_center(user)

    def _ask_for_location(
        self, request: SearchRequest, intent: PlaceIntent, started: float
    ) -> SearchResponse:
        """Build the reply that asks the caller for a location.

        No model call is made and nothing is persisted: the turn has not
        happened yet, and asking for permission should not cost a completion or
        leave a half-exchange in the transcript.

        Args:
            request: The validated search request.
            intent: The place intent that needs a location.
            started: When the turn began, for the latency figure.

        Returns:
            A response whose ``location_required`` flag tells the client to ask.
        """
        message = self._location_prompt(intent)
        return SearchResponse(
            conversation_id=request.conversation_id or _NIL_UUID,
            title="Location needed",
            answer=message,
            message=_placeholder_message(message, MessageRole.ASSISTANT),
            user_message=_placeholder_message(request.message, MessageRole.USER),
            decision=SearchDecision(
                needs_search=False,
                query=request.message,
                reason="A location is needed first.",
                confidence=1.0,
                decided_by="rule",
            ),
            model="",
            usage=TokenUsageResponse(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            created=False,
            place_intent=intent,
            location_required=True,
        )

    @staticmethod
    def _location_prompt(intent: PlaceIntent) -> str:
        """Return the sentence shown when a location is needed."""
        what = intent.category.label if intent.category else "places"
        return (
            f"I can look for {what} near you — share your location, or tell me "
            "the area you are in, and I will search."
        )

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    async def retrieve(
        self, decision: SearchDecision, *, max_results: int | None = None
    ) -> SearchOutcome:
        """Fetch and rank the sources a decision calls for.

        A provider failure is reported, not raised: the assistant answers from
        what it knows rather than refusing the turn outright.

        Args:
            decision: The decision produced for this message.
            max_results: Number of sources to retrieve.

        Returns:
            The retrieval outcome, empty when no search was needed.
        """
        if not decision.needs_search:
            return SearchOutcome()
        if not self.provider.is_available:
            self.log.warning("Search was called for but no provider is configured")
            return SearchOutcome(failed=True)

        limit = max_results or self.settings.SEARCH_MAX_RESULTS
        key = self.search_cache.results_key(
            decision.query, category=decision.category, max_results=limit
        )
        started = time.perf_counter()

        if (cached := await self.search_cache.get(key)) is not None:
            self.log.info(
                "Search cache hit (query={!r}, category={}, results={})",
                decision.query,
                decision.category.value,
                len(cached),
            )
            return SearchOutcome(
                results=cached,
                provider=self.provider.provider,
                cached=True,
                duration_ms=self._elapsed(started),
            )

        self.log.info(
            "Search cache miss (query={!r}, category={})",
            decision.query,
            decision.category.value,
        )

        leading = await self.search_cache.acquire_lead(key)
        if not leading and (shared := await self.search_cache.await_leader(key)) is not None:
            return SearchOutcome(
                results=shared,
                provider=self.provider.provider,
                cached=True,
                duration_ms=self._elapsed(started),
            )

        try:
            response = await self.provider.search(
                decision.query, category=decision.category, max_results=limit
            )
        except QuerylyError as exc:
            self.log.warning("Search failed ({}); answering without sources", exc.error_code.value)
            return SearchOutcome(failed=True, duration_ms=self._elapsed(started))
        finally:
            await self.search_cache.release_lead(key)

        ranked = self.ranking.rank(response.results, category=decision.category, limit=limit)
        await self.search_cache.set(key, ranked, category=decision.category)

        duration_ms = self._elapsed(started)
        self.log.info(
            "Search done (provider={}, raw={}, kept={}, duration={:.0f}ms)",
            response.provider,
            len(response.results),
            len(ranked),
            duration_ms,
        )
        return SearchOutcome(
            results=ranked,
            provider=response.provider,
            cached=False,
            duration_ms=duration_ms,
        )

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    @property
    def history_reader(self) -> HistoryService:
        """Return the shared history service, bound to this repository.

        Reading history is identical for web searches and map searches, so both
        modules delegate to one service rather than keeping two copies of the
        same paging, filtering and statistics code.
        """
        return HistoryService(history=self.history, config=self.settings)

    async def list_history(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        term: str | None = None,
        provider: str | None = None,
        cached: bool | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> Page[SearchHistory]:
        """Return a page of the user's recorded web searches.

        Map searches are excluded: they are a separate list in the product and
        are read through ``/location/history``.

        Args:
            user_id: Owner whose history to read.
            params: Validated pagination parameters.
            term: Optional free-text term matched against the query.
            provider: Keep only entries answered by this provider.
            cached: Keep only cached or uncached entries.
            since: Keep only entries at or after this instant.
            until: Keep only entries at or before this instant.

        Returns:
            A page of history entries, newest first by default.
        """
        return await self.history_reader.list_for_user(
            user_id,
            params,
            search_types=WEB_SEARCH_TYPES,
            term=term,
            provider=provider,
            cached=cached,
            since=since,
            until=until,
        )

    async def delete_history_entry(self, entry_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Delete one recorded web search.

        Args:
            entry_id: Entry to delete.
            user_id: Expected owner.

        Raises:
            NotFoundError: If it is missing, owned by someone else, or is a map
                search rather than a web search.
        """
        await self.history_reader.delete_one(entry_id, user_id, search_types=WEB_SEARCH_TYPES)

    async def clear_history(self, user_id: uuid.UUID) -> int:
        """Delete every web search a user has recorded.

        The location history is left alone: the two are separate lists to the
        user, and clearing one should not empty the other.

        Args:
            user_id: Owner whose history to clear.

        Returns:
            The number of entries deleted.
        """
        return await self.history_reader.clear(user_id, search_types=WEB_SEARCH_TYPES)

    async def history_stats(self, user_id: uuid.UUID) -> SearchHistoryStats:
        """Return aggregate web-search activity for a user.

        Args:
            user_id: Account to summarise.

        Returns:
            Totals, per-category counts and the most frequent queries.
        """
        return await self.history_reader.stats(user_id, search_types=WEB_SEARCH_TYPES)

    @staticmethod
    def to_history_response(entry: SearchHistory) -> SearchHistoryResponse:
        """Render a stored history entry for the API."""
        return SearchHistoryResponse.model_validate(entry)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _decide(self, request: SearchRequest) -> SearchDecision:
        """Run the decision stage for a request."""
        return await self.decisions.decide(
            request.message,
            force_search=request.force_search,
            search_enabled=request.search_enabled and self.provider.is_available,
            category=request.category,
        )

    def _prompt_context(
        self, user: User, outcome: SearchOutcome, nearby: NearbyResponse | None = None
    ) -> PromptContext:
        """Build the prompt context, grounded in whatever the turn retrieved."""
        return PromptContext(
            user=user,
            search_results=[result.model_dump(mode="json") for result in outcome.results] or None,
            businesses=(
                [place.model_dump(mode="json") for place in nearby.results] if nearby else None
            )
            or None,
            location=(
                nearby.location.model_dump(mode="json")
                if nearby is not None and nearby.location is not None
                else None
            ),
        )

    def _chat_request(self, request: SearchRequest) -> ChatRequest:
        """Translate a search request into the chat request that answers it."""
        return ChatRequest(
            message=request.message,
            conversation_id=request.conversation_id,
            model=request.model or self.settings.search_answer_model,
        )

    async def _record(
        self,
        user: User,
        decision: SearchDecision,
        outcome: SearchOutcome,
        *,
        conversation_id: uuid.UUID | None,
    ) -> None:
        """Record a search in the user's history, if one was performed.

        History is a convenience, not part of the answer, so a failure to write
        it is logged and swallowed rather than losing a reply the user already
        received.

        Args:
            user: The signed-in account.
            decision: The decision behind the turn.
            outcome: What the retrieval produced.
            conversation_id: Conversation the turn belongs to.
        """
        if not decision.needs_search:
            return

        try:
            await self.history.record_web_search(
                user.id,
                query=decision.query,
                search_type=decision.category,
                provider=outcome.provider,
                result_count=len(outcome.results),
                duration_ms=int(outcome.duration_ms),
                cached=outcome.cached,
                conversation_id=conversation_id,
            )
        except Exception as exc:
            self.log.opt(exception=exc).error("Could not record a search in the history")

    @staticmethod
    def _elapsed(started: float) -> float:
        """Return milliseconds elapsed since ``started``."""
        return round((time.perf_counter() - started) * 1000, 2)


def _no_place_intent(reason: str) -> PlaceIntent:
    """Return an intent saying no nearby place is wanted."""
    return PlaceIntent(
        needs_places=False,
        category=None,
        keyword=None,
        radius_meters=None,
        reason=reason,
        confidence=1.0,
        decided_by="rule",
    )


def _placeholder_message(content: str, role: MessageRole) -> MessageResponse:
    """Build an unsaved message for a turn that was never persisted.

    The location prompt is returned before any model call, so there is no
    stored row to reference; this keeps the response shape identical to a
    normal answer without inventing a database record.

    Args:
        content: Text of the message.
        role: Who the message is from.

    Returns:
        A message response with a nil identifier.
    """
    now = utc_now()
    return MessageResponse(
        id=_NIL_UUID,
        conversation_id=_NIL_UUID,
        role=role,
        content=content,
        token_count=0,
        created_at=now,
        updated_at=now,
    )


__all__ = ["SearchOutcome", "SearchService", "SearchStreamEvent"]
