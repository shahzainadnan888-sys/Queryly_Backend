"""AI-powered web-search endpoints."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis

from app.core.config import Settings
from app.core.constants import SSE_MEDIA_TYPE, Tags
from app.core.database import SessionFactory
from app.core.dependencies import (
    ActiveUserDep,
    GroqServiceDep,
    NominatimServiceDep,
    OverpassServiceDep,
    PaginationDep,
    PromptBuilderDep,
    RedisDep,
    RequestQueueServiceDep,
    SearchServiceDep,
    SessionFactoryDep,
    SettingsDep,
    TavilyServiceDep,
    build_search_service,
)
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.schemas.search import (
    SearchDeletionResult,
    SearchHistoryResponse,
    SearchHistoryStats,
    SearchRequest,
    SearchResponse,
    SearchStreamEvent,
)
from app.services.groq_service import GroqService
from app.services.metrics_service import metrics
from app.services.nominatim_service import NominatimService
from app.services.overpass_service import OverpassService
from app.services.prompts import SystemPromptBuilder
from app.services.tavily_service import TavilyService
from app.utils.response import paginated_response, success_response
from app.utils.sse import sse_error, sse_event, sse_sentinel

log = get_logger(__name__)

router = APIRouter(prefix="/search", tags=[Tags.SEARCH.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_UPSTREAM_ERRORS: ResponseSpec = {
    status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    status.HTTP_502_BAD_GATEWAY: {"model": ErrorResponse},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    status.HTTP_504_GATEWAY_TIMEOUT: {"model": ErrorResponse},
}

_PIPELINE_DESCRIPTION = (
    "The assistant decides for itself whether the question needs the live web.\n\n"
    "`Hi` and `My name is John` are answered directly; `latest iPhone`, "
    "`who won today's match` and `current Bitcoin price` are searched first. "
    "Obvious cases are settled by rule without a model call; the rest go to a "
    "small classifier.\n\n"
    "When a search runs, results are cached, de-duplicated and ranked by "
    "relevance, freshness and domain authority before the top sources are given "
    "to the model, which answers in its own words and ends with a `Sources:` "
    "list. Raw provider output is never returned to the client as the answer.\n\n"
    "A search failure degrades the turn rather than failing it: the assistant "
    "answers from what it knows and `decision.needs_search` still reports that "
    "a search was wanted."
)


@router.post(
    "",
    response_model=APIResponse[SearchResponse],
    summary="Ask a question, searched only if needed",
    description=_PIPELINE_DESCRIPTION,
    responses=_UNAUTHORIZED | _NOT_FOUND | _UPSTREAM_ERRORS,
)
async def search(
    payload: SearchRequest,
    user: ActiveUserDep,
    service: SearchServiceDep,
    queue: RequestQueueServiceDep,
) -> APIResponse[SearchResponse]:
    """Answer a message, consulting the web only when it needs it.

    An identical question from the same caller, still in flight, is rejected
    with `409 duplicate_request`. Identical questions from *different* callers
    are not — those share the searched results through the search cache, which
    is the cheaper half of the same problem.
    """
    fingerprint = queue.fingerprint("search", user.id, payload.conversation_id, payload.message)
    async with await queue.guard("search", fingerprint):
        result = await service.answer(user, payload)
    message = "Answered using web search." if result.decision.needs_search else "Answered directly."
    return success_response(result, message=message)


@router.post(
    "/stream",
    summary="Ask a question and stream the answer",
    description=(
        f"{_PIPELINE_DESCRIPTION}\n\n"
        "The reply arrives as **server-sent events** (`text/event-stream`). "
        "Each line is `data: <json>` carrying an `event` field:\n\n"
        "- `decision` — whether the web will be consulted, and why.\n"
        "- `sources` — the ranked sources, sent before the first token so the "
        "client can render citations immediately.\n"
        "- `start`, `delta`, `done`, `error` — the chat stream's own events.\n\n"
        "The stream closes with `data: [DONE]`."
    ),
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "description": "A stream of server-sent events.",
            "content": {
                SSE_MEDIA_TYPE: {
                    "schema": SearchStreamEvent.model_json_schema(),
                    "example": (
                        'data: {"event":"decision","decision":{"needs_search":true,'
                        '"category":"finance","query":"current Bitcoin price",'
                        '"reason":"Asks for current information.","confidence":0.9,'
                        '"decided_by":"rule"}}\n\n'
                        'data: {"event":"sources","results":[{"title":"Bitcoin price today",'
                        '"url":"https://example.dev/btc","domain":"example.dev",'
                        '"rank_score":0.87}],"provider":"tavily","cached":false}\n\n'
                        'data: {"event":"start","conversation_id":"6f1c9a2e-…"}\n\n'
                        'data: {"event":"delta","content":"Bitcoin is trading "}\n\n'
                        'data: {"event":"done","message_id":"9a8b…",'
                        '"usage":{"total_tokens":812}}\n\n'
                        "data: [DONE]\n\n"
                    ),
                }
            },
        }
    }
    | _UNAUTHORIZED
    | _NOT_FOUND
    | _UPSTREAM_ERRORS,
)
async def search_stream(
    payload: SearchRequest,
    user: ActiveUserDep,
    request: Request,
    session_factory: SessionFactoryDep,
    groq: GroqServiceDep,
    prompts: PromptBuilderDep,
    provider: TavilyServiceDep,
    cache: RedisDep,
    geocoder: NominatimServiceDep,
    place_provider: OverpassServiceDep,
    config: SettingsDep,
) -> StreamingResponse:
    """Answer a message as a stream, announcing the decision and sources first."""
    return StreamingResponse(
        _event_stream(
            user.id,
            payload,
            request,
            session_factory,
            groq=groq,
            prompts=prompts,
            provider=provider,
            cache=cache,
            geocoder=geocoder,
            place_provider=place_provider,
            config=config,
        ),
        media_type=SSE_MEDIA_TYPE,
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


async def _event_stream(
    user_id: uuid.UUID,
    payload: SearchRequest,
    request: Request,
    session_factory: SessionFactory,
    *,
    groq: GroqService,
    prompts: SystemPromptBuilder,
    provider: TavilyService,
    cache: Redis,
    geocoder: NominatimService,
    place_provider: OverpassService,
    config: Settings,
) -> AsyncIterator[str]:
    """Yield the pipeline's events as server-sent event frames.

    The generator outlives the request-scoped session — FastAPI closes a
    ``yield`` dependency before the response body is sent — so it opens one of
    its own from the injected factory and assembles the pipeline around it with
    :func:`~app.core.dependencies.build_search_service`, the same wiring the
    non-streaming endpoint uses. Everything else arrives already resolved, which
    keeps the whole path overridable in tests.

    Args:
        user_id: Account the turn belongs to.
        payload: The validated search request.
        request: The live request, polled to notice a disconnect.
        session_factory: Opens the session this generator owns.
        groq: The AI provider client.
        prompts: Builder assembling the system prompt.
        provider: The search provider client.
        cache: Redis client backing the pipeline's caches.
        geocoder: Geocoding client.
        place_provider: Nearby-place provider client.
        config: Settings instance.

    Yields:
        Encoded ``data:`` frames, terminated by the done sentinel.
    """
    try:
        async with session_factory() as session:
            user: User | None = await UserRepository(session).get(user_id)
            if user is None:  # pragma: no cover - the token was just validated
                yield sse_error("unauthorized", "The account no longer exists.")
                yield sse_sentinel()
                return

            service = build_search_service(
                session,
                groq=groq,
                prompts=prompts,
                provider=provider,
                cache=cache,
                geocoder=geocoder,
                place_provider=place_provider,
                config=config,
            )
            async for event in service.stream(user, payload):
                yield sse_event(event.model_dump(mode="json"))
                if await request.is_disconnected():
                    log.info("Client disconnected mid-stream; stopping generation")
                    metrics.record_stream(cancelled=True)
                    break
            else:
                metrics.record_stream()
    except asyncio.CancelledError:
        # The connection was dropped rather than closed; stop quietly.
        log.info("Search stream cancelled for account {}", user_id)
        metrics.record_stream(cancelled=True)
        raise
    except QuerylyError as exc:
        log.warning("Search stream rejected: {}", exc.error_code.value)
        yield sse_error(exc.error_code.value, exc.message)
    except Exception as exc:
        # Anything at all: the stream has already begun, so the failure has to
        # be delivered as an event rather than as a status code.
        log.opt(exception=exc).error("Unhandled failure while streaming a search answer")
        yield sse_error("internal_error", "The answer could not be completed.")

    yield sse_sentinel()


@router.get(
    "/history",
    response_model=APIResponse[list[SearchHistoryResponse]],
    summary="List my searches",
    description=(
        "Returns the searches the signed-in user has run, newest first, with "
        "pagination metadata in `meta.pagination`.\n\n"
        "Only searches that actually reached a provider are recorded — messages "
        "answered without the web are not, and map searches appear under "
        "`/location/history` instead.\n\n"
        "Filter with `provider` (which upstream answered), `cached` (whether "
        "the answer avoided an upstream call), and `since`/`until` to bound "
        "the period. Pass `q` to match the query text, or `sort_by`/`sort_order` "
        "(`created_at`, `query`, `search_type`, `duration_ms`, `result_count`) "
        "to change the ordering."
    ),
    responses=_UNAUTHORIZED,
)
async def list_search_history(
    user: ActiveUserDep,
    service: SearchServiceDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=200, description="Free-text query search.")] = None,
    provider: Annotated[
        str | None, Query(max_length=50, description="Keep only this provider's entries.")
    ] = None,
    cached: Annotated[
        bool | None, Query(description="Keep only cached, or only uncached, entries.")
    ] = None,
    since: Annotated[
        datetime | None, Query(description="Keep only entries at or after this instant (UTC).")
    ] = None,
    until: Annotated[
        datetime | None, Query(description="Keep only entries at or before this instant (UTC).")
    ] = None,
) -> APIResponse[list[SearchHistoryResponse]]:
    """Return a page of the caller's search history."""
    page = await service.list_history(
        user.id, pagination, term=q, provider=provider, cached=cached, since=since, until=until
    )
    return paginated_response(
        [service.to_history_response(entry) for entry in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Search history retrieved.",
    )


@router.get(
    "/history/statistics",
    response_model=APIResponse[SearchHistoryStats],
    summary="My search statistics",
    description="Returns how many searches were run, how many were cached, and the top queries.",
    responses=_UNAUTHORIZED,
)
async def search_history_statistics(
    user: ActiveUserDep, service: SearchServiceDep
) -> APIResponse[SearchHistoryStats]:
    """Return aggregate search activity for the caller."""
    return success_response(
        await service.history_stats(user.id), message="Search statistics retrieved."
    )


@router.delete(
    "/history/{entry_id}",
    response_model=APIResponse[None],
    summary="Delete one search",
    description=(
        "Removes a single entry from the signed-in user's search history. An "
        "entry belonging to someone else — or a map search, which lives under "
        "`/location/history` — answers `404`."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def delete_search_history_entry(
    entry_id: Annotated[uuid.UUID, Path(description="History entry identifier.")],
    user: ActiveUserDep,
    service: SearchServiceDep,
) -> APIResponse[None]:
    """Delete one entry from the caller's search history."""
    await service.delete_history_entry(entry_id, user.id)
    return success_response(None, message="History entry deleted.")


@router.delete(
    "/history",
    response_model=APIResponse[SearchDeletionResult],
    summary="Clear my search history",
    description=(
        "Deletes every search the signed-in user has recorded. The conversations "
        "those searches informed are left untouched."
    ),
    responses=_UNAUTHORIZED,
)
async def clear_search_history(
    user: ActiveUserDep, service: SearchServiceDep
) -> APIResponse[SearchDeletionResult]:
    """Delete the caller's search history."""
    removed = await service.clear_history(user.id)
    return success_response(
        SearchDeletionResult(deleted=removed), message=f"Deleted {removed} history entr(ies)."
    )
