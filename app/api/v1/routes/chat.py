"""AI chat endpoints: conversations, completions and streaming."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, status
from fastapi.responses import StreamingResponse

from app.common.enums import MessageRole
from app.core.constants import SSE_DONE_SENTINEL, SSE_MEDIA_TYPE, CacheNamespace, CacheScope, Tags
from app.core.database import SessionFactory
from app.core.dependencies import (
    ActiveUserDep,
    CacheServiceDep,
    ChatServiceDep,
    ConversationServiceDep,
    GroqServiceDep,
    MessageServiceDep,
    PaginationDep,
    PromptBuilderDep,
    RequestQueueServiceDep,
    RevisionServiceDep,
    SessionFactoryDep,
    UsageServiceDep,
)
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ChatStreamEvent,
    ConversationDetailResponse,
    ConversationResponse,
    ConversationStateRequest,
    ConversationStats,
    CreateConversationRequest,
    DeletionResult,
    RenameConversationRequest,
    TokenUsageResponse,
    UsageSummaryResponse,
)
from app.schemas.message import (
    EditMessageRequest,
    MessageResponse,
    MessageSearchHit,
    RegenerateRequest,
)
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec, error_responses
from app.services.cache_service import CacheService
from app.services.chat_service import ChatService
from app.services.conversation_service import ConversationService
from app.services.groq_service import GroqService
from app.services.message_service import MessageService
from app.services.metrics_service import metrics
from app.services.prompts import SystemPromptBuilder
from app.utils.datetime_utils import utc_now
from app.utils.response import paginated_response, success_response
from app.utils.sse import sse_error, sse_event, sse_sentinel

log = get_logger(__name__)

router = APIRouter(prefix="/chat", tags=[Tags.CHAT.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}
_NOT_FOUND: ResponseSpec = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_AI_ERRORS: ResponseSpec = {
    status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
    status.HTTP_502_BAD_GATEWAY: {"model": ErrorResponse},
    status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    status.HTTP_504_GATEWAY_TIMEOUT: {"model": ErrorResponse},
}

ConversationIdPath = Annotated[uuid.UUID, Path(description="Conversation identifier.")]


# ----------------------------------------------------------------------
# Completions
# ----------------------------------------------------------------------
@router.post(
    "",
    response_model=APIResponse[ChatResponse],
    summary="Send a message",
    description=(
        "Sends a message to the assistant and waits for the complete reply.\n\n"
        "Omit `conversation_id` to start a new conversation — its title is "
        "derived from the message — or supply one to continue an existing "
        "thread. Both messages are persisted before the response returns, and "
        "the conversation's running token totals are updated.\n\n"
        "Model, temperature and length may be overridden per request; otherwise "
        "the configured defaults apply."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND | _AI_ERRORS,
)
async def send_message(
    payload: ChatRequest,
    user: ActiveUserDep,
    chat: ChatServiceDep,
    queue: RequestQueueServiceDep,
) -> APIResponse[ChatResponse]:
    """Run one chat turn and return the assistant's reply.

    An identical message sent to the same conversation while the first one is
    still running is rejected with `409 duplicate_request` rather than answered
    twice: a double-tap would otherwise buy a second completion and write the
    same exchange into the transcript again.
    """
    fingerprint = queue.fingerprint(
        "chat", user.id, payload.conversation_id, payload.message, payload.model
    )
    async with await queue.guard("chat", fingerprint):
        result = await chat.send(user, payload)
    return success_response(result, message="Reply generated.")


@router.post(
    "/stream",
    summary="Send a message and stream the reply",
    description=(
        "Same as `POST /chat`, but the reply arrives token by token as "
        "**server-sent events** (`text/event-stream`).\n\n"
        "Each line is `data: <json>`, and every payload carries an `event` "
        "field:\n\n"
        "- `start` — the conversation id, title and model, sent before any "
        "token; the user's message is already persisted at this point.\n"
        "- `delta` — a `content` fragment to append to the reply.\n"
        "- `done` — the stored reply's id and the exchange's token usage.\n"
        "- `error` — a failure that occurred after the stream began; the HTTP "
        "status is already `200` by then, so the code appears here instead.\n\n"
        "The stream closes with `data: [DONE]`. Because this endpoint does not "
        "return JSON, it is the one place that does not use the standard "
        "response envelope."
    ),
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "description": "A stream of server-sent events.",
            "content": {
                SSE_MEDIA_TYPE: {
                    "schema": ChatStreamEvent.model_json_schema(),
                    "example": (
                        'data: {"event":"start","conversation_id":"6f1c9a2e-…",'
                        '"title":"Explain database indexes","model":"llama-3.3-70b-versatile",'
                        '"created":true,"user_message_id":"1b2c…"}\n\n'
                        'data: {"event":"delta","content":"An index "}\n\n'
                        'data: {"event":"delta","content":"is a lookup structure"}\n\n'
                        'data: {"event":"done","conversation_id":"6f1c9a2e-…","message_id":"9a8b…",'
                        '"model":"llama-3.3-70b-versatile","usage":{"prompt_tokens":42,'
                        '"completion_tokens":128,"total_tokens":170,"estimated":false},'
                        '"finish_reason":"stop","latency_ms":812.4}\n\n'
                        "data: [DONE]\n\n"
                    ),
                }
            },
        }
    }
    | _UNAUTHORIZED
    | _NOT_FOUND
    | _AI_ERRORS,
)
async def stream_message(
    payload: ChatRequest,
    user: ActiveUserDep,
    request: Request,
    session_factory: SessionFactoryDep,
    groq: GroqServiceDep,
    prompts: PromptBuilderDep,
    cache: CacheServiceDep,
) -> StreamingResponse:
    """Run one chat turn, streaming the reply as server-sent events."""
    return StreamingResponse(
        _event_stream(user.id, payload, request, session_factory, groq, prompts, cache),
        media_type=SSE_MEDIA_TYPE,
        headers={
            # Keep proxies from buffering the stream into one response.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


async def _event_stream(
    user_id: uuid.UUID,
    payload: ChatRequest,
    request: Request,
    session_factory: SessionFactory,
    groq: GroqService,
    prompts: SystemPromptBuilder,
    cache: CacheService,
) -> AsyncIterator[str]:
    """Yield the turn's events as server-sent event frames.

    The generator runs after the endpoint has returned, by which point the
    request-scoped session is already closed, so it opens and owns a session of
    its own. That session commits when the turn finishes, which is what makes
    the transcript durable even if the client disconnects halfway.

    Args:
        user_id: Account the turn belongs to.
        payload: The validated chat request.
        request: The live request, polled to notice a disconnect.
        session_factory: Opens the session this generator owns.
        groq: The AI provider client, resolved through dependency injection so
            it stays overridable from here.
        prompts: Builder assembling the system prompt.
        cache: Application cache, passed through so the conversation listing is
            invalidated by a streamed turn exactly as it is by a plain one.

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

            chat = ChatService(
                conversations=ConversationService(
                    conversations=ConversationRepository(session), cache=cache
                ),
                messages=MessageService(messages=MessageRepository(session)),
                groq=groq,
                prompts=prompts,
            )

            async for event in chat.stream(user, payload):
                yield sse_event(event.model_dump(mode="json"))
                if await request.is_disconnected():
                    log.info("Client disconnected mid-stream; stopping generation")
                    metrics.record_stream(cancelled=True)
                    break
            else:
                metrics.record_stream()
    except asyncio.CancelledError:
        # The connection was dropped rather than closed. Nothing more can be
        # written to it, so stop quietly and let the cancellation propagate.
        log.info("Chat stream cancelled for account {}", user_id)
        metrics.record_stream(cancelled=True)
        raise
    except QuerylyError as exc:
        log.warning("Chat stream rejected: {}", exc.error_code.value)
        yield sse_error(exc.error_code.value, exc.message)
    except Exception as exc:
        # Anything at all: a half-written stream must still close cleanly, so
        # the failure becomes an event rather than a dropped connection.
        log.opt(exception=exc).error("Unhandled failure while streaming a chat reply")
        yield sse_error("internal_error", "The reply could not be completed.")

    yield sse_sentinel()


# ----------------------------------------------------------------------
# Conversations
# ----------------------------------------------------------------------
@router.post(
    "/conversations",
    response_model=APIResponse[ConversationResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create a conversation",
    description=(
        "Opens an empty conversation and returns it.\n\n"
        "Most clients do not need this: sending a message without a "
        "`conversation_id` creates one and titles it from the message, in a "
        "single round trip. Use this when the thread must exist before the "
        "user has typed anything — a new-chat screen that needs somewhere to "
        "attach a file, for instance.\n\n"
        "An empty conversation is swept away by the retention job if nothing "
        "is ever said in it, so an abandoned one does not linger in the "
        "sidebar."
    ),
    responses=_UNAUTHORIZED,
)
async def create_conversation(
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    payload: CreateConversationRequest | None = None,
) -> APIResponse[ConversationResponse]:
    """Open an empty conversation for the caller."""
    conversation = await conversations.create(user.id, title=payload.title if payload else None)
    return success_response(
        conversations.to_response(conversation, message_count=0),
        message="Conversation created.",
    )


@router.get(
    "/conversations",
    response_model=APIResponse[list[ConversationResponse]],
    summary="List my conversations",
    description=(
        "Returns the signed-in user's conversations, most recently active "
        "first, with pagination metadata in `meta.pagination`.\n\n"
        "Pass `q` to match titles, or `sort_by`/`sort_order` "
        "(`created_at`, `updated_at`, `title`, `last_message_at`) to override "
        "the activity ordering."
    ),
    responses=_UNAUTHORIZED,
)
async def list_conversations(
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    cache: CacheServiceDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=200, description="Free-text title search.")] = None,
    archived: Annotated[
        bool | None,
        Query(description="Show only archived threads, or only unarchived ones."),
    ] = False,
    pinned: Annotated[bool | None, Query(description="Show only pinned threads.")] = None,
) -> APIResponse[list[ConversationResponse]]:
    """Return a page of the caller's conversations, cached per page.

    The listing is read far more often than it changes — a client polls it,
    every chat turn returns to it — so a rendered page is cached for the
    conversation TTL. Any write to a thread bumps the user's cache version, so
    a stale page can never be served after a rename, a new message or a
    deletion.
    """

    async def render() -> dict[str, object]:
        """Read and render one page of conversations."""
        page = (
            await conversations.search_for_user(user.id, q, pagination)
            if q
            else await conversations.list_for_user(
                user.id, pagination, archived=archived, pinned=pinned
            )
        )
        counts = await conversations.message_counts([item.id for item in page.items])
        return {
            "items": [
                conversations.to_response(item, message_count=counts.get(item.id, 0))
                for item in page.items
            ],
            "total_items": page.pagination.total_items,
        }

    key = await cache.build_key(
        CacheNamespace.CONVERSATION_LIST,
        pagination.page,
        pagination.page_size,
        pagination.sort_by or "activity",
        pagination.sort_order.value,
        q or "-",
        f"archived={archived}",
        f"pinned={pinned}",
        scope=CacheScope.USER,
        scope_id=user.id,
    )
    payload = await cache.get_or_set(
        key,
        render,
        namespace=CacheNamespace.CONVERSATION_LIST,
        loader=_conversation_page_loader,
    )

    return paginated_response(
        payload["items"],
        page=pagination.page,
        page_size=pagination.page_size,
        total_items=int(payload["total_items"]),
        message="Conversations retrieved.",
    )


def _conversation_page_loader(payload: object) -> dict[str, object]:
    """Rebuild a cached conversation page, rejecting anything unexpected.

    A payload the loader refuses is treated as a miss and dropped, so a schema
    change between deployments cannot serve a half-decoded response.
    """
    if not isinstance(payload, dict) or "items" not in payload:
        raise ValueError("Cached conversation page is malformed.")
    return {
        "items": [ConversationResponse.model_validate(item) for item in payload["items"]],
        "total_items": int(payload.get("total_items", 0)),
    }


@router.get(
    "/conversations/statistics",
    response_model=APIResponse[ConversationStats],
    summary="My chat usage",
    description="Returns conversation, message and token counts for the signed-in user.",
    responses=_UNAUTHORIZED,
)
async def conversation_statistics(
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationStats]:
    """Return aggregate chat usage for the caller."""
    states = await conversations.state_counts(user.id)
    stats = ConversationStats(
        conversations=states["total"],
        messages=await messages.messages.count_for_user(user.id),
        total_tokens=await conversations.total_tokens(user.id),
        by_role=await messages.messages.count_by_role_for_user(user.id),
        archived=states["archived"],
        pinned=states["pinned"],
    )
    return success_response(stats, message="Chat statistics retrieved.")


@router.get(
    "/conversations/{conversation_id}",
    response_model=APIResponse[ConversationDetailResponse],
    summary="Get a conversation",
    description=(
        "Returns a conversation with a page of its transcript, oldest message "
        "first. Pagination metadata for the messages is in `meta.pagination`.\n\n"
        "A conversation owned by another account reports `404`."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def get_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
    pagination: PaginationDep,
) -> APIResponse[ConversationDetailResponse]:
    """Return one conversation and a page of its messages."""
    conversation = await conversations.get_owned(conversation_id, user.id)
    page = await messages.paginate(conversation_id, pagination)
    summary = conversations.to_response(conversation, message_count=page.pagination.total_items)

    detail = ConversationDetailResponse(
        **summary.model_dump(exclude={"usage"}),
        usage=TokenUsageResponse(
            prompt_tokens=conversation.prompt_tokens,
            completion_tokens=conversation.completion_tokens,
            total_tokens=conversation.total_tokens,
        ),
        messages=[messages.to_response(message) for message in page.items],
    )
    return success_response(
        detail,
        message="Conversation retrieved.",
        meta={"pagination": page.pagination.model_dump()},
    )


@router.patch(
    "/conversations/{conversation_id}",
    response_model=APIResponse[ConversationResponse],
    summary="Rename a conversation",
    description="Gives a conversation a new title. Only its owner may rename it.",
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def rename_conversation(
    conversation_id: ConversationIdPath,
    payload: RenameConversationRequest,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Rename one of the caller's conversations."""
    conversation = await conversations.rename(conversation_id, user.id, payload.title)
    count = await messages.count(conversation_id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation renamed.",
    )


@router.post(
    "/conversations/{conversation_id}/archive",
    response_model=APIResponse[ConversationResponse],
    summary="Archive a conversation",
    description=(
        "Hides a finished conversation from the default listing without "
        "deleting it — the middle ground between keeping it in the way and "
        "losing it. Archiving also unpins the thread: a hidden conversation "
        "pinned to the top of a list nobody sees is a contradiction.\n\n"
        "Pass `archived=true` to `GET /chat/conversations` to see them again, "
        "or restore one with `POST /chat/conversations/{conversation_id}/restore`."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def archive_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Archive one of the caller's conversations."""
    conversation = await conversations.set_archived(conversation_id, user.id, archived=True)
    count = await messages.messages.count_for_conversation(conversation.id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation archived.",
    )


@router.post(
    "/conversations/{conversation_id}/restore",
    response_model=APIResponse[ConversationResponse],
    summary="Restore an archived conversation",
    description="Returns an archived conversation to the default listing.",
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def restore_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Restore one of the caller's archived conversations."""
    conversation = await conversations.set_archived(conversation_id, user.id, archived=False)
    count = await messages.messages.count_for_conversation(conversation.id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation restored.",
    )


@router.put(
    "/conversations/{conversation_id}/pin",
    response_model=APIResponse[ConversationResponse],
    summary="Set the pinned state",
    description=(
        "Pins or unpins a conversation according to the `pinned` field. "
        "`POST .../pin` and `POST .../unpin` do the same thing without a body "
        "and are usually easier to call.\n\n"
        "Pinned conversations sort above everything else in the listing, "
        "whatever their last activity. Archiving a thread unpins it."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def set_conversation_pinned(
    conversation_id: ConversationIdPath,
    payload: ConversationStateRequest,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Pin or unpin one of the caller's conversations."""
    conversation = await conversations.set_pinned(conversation_id, user.id, pinned=payload.pinned)
    count = await messages.messages.count_for_conversation(conversation.id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation pinned." if payload.pinned else "Conversation unpinned.",
    )


@router.post(
    "/conversations/{conversation_id}/pin",
    response_model=APIResponse[ConversationResponse],
    summary="Pin a conversation",
    description=(
        "Pins a conversation to the top of the listing, whatever its last "
        "activity. Archiving a thread unpins it."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def pin_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Pin one of the caller's conversations."""
    conversation = await conversations.set_pinned(conversation_id, user.id, pinned=True)
    count = await messages.messages.count_for_conversation(conversation.id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation pinned.",
    )


@router.post(
    "/conversations/{conversation_id}/unpin",
    response_model=APIResponse[ConversationResponse],
    summary="Unpin a conversation",
    description="Returns a pinned conversation to the normal activity ordering.",
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def unpin_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
) -> APIResponse[ConversationResponse]:
    """Unpin one of the caller's conversations."""
    conversation = await conversations.set_pinned(conversation_id, user.id, pinned=False)
    count = await messages.messages.count_for_conversation(conversation.id)
    return success_response(
        conversations.to_response(conversation, message_count=count),
        message="Conversation unpinned.",
    )


@router.delete(
    "/conversations/{conversation_id}",
    response_model=APIResponse[DeletionResult],
    summary="Delete a conversation",
    description=(
        "Deletes a conversation and, by cascade, every message in it. Only its owner may delete it."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def delete_conversation(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
) -> APIResponse[DeletionResult]:
    """Delete one of the caller's conversations."""
    await conversations.delete(conversation_id, user.id)
    return success_response(DeletionResult(deleted=1), message="Conversation deleted.")


@router.delete(
    "/conversations",
    response_model=APIResponse[DeletionResult],
    summary="Delete all my conversations",
    description=(
        "Deletes every conversation the signed-in user owns, and by cascade "
        "every message in them. This cannot be undone."
    ),
    responses=_UNAUTHORIZED,
)
async def delete_all_conversations(
    user: ActiveUserDep, conversations: ConversationServiceDep
) -> APIResponse[DeletionResult]:
    """Delete every conversation the caller owns."""
    removed = await conversations.delete_all(user.id)
    return success_response(
        DeletionResult(deleted=removed),
        message=f"Deleted {removed} conversation(s).",
    )


# ----------------------------------------------------------------------
# Messages
# ----------------------------------------------------------------------
@router.get(
    "/messages/{conversation_id}",
    response_model=APIResponse[list[MessageResponse]],
    summary="Read a transcript",
    description=(
        "Returns a page of one conversation's messages, **oldest first** — a "
        "transcript is read top to bottom, which is the opposite of the "
        "newest-first ordering used elsewhere.\n\n"
        "Each message carries its Markdown body, the model and latency for an "
        "assistant reply, any attachments, and its revision history: `edited` "
        "with `previous_versions` when the body was rewritten, and "
        "`superseded_by_id` when a newer generation replaced it.\n\n"
        "A client that wants only the current thread should skip messages "
        "carrying `superseded_by_id`; one offering "
        "“show other attempts” keeps them."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND,
)
async def list_messages(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    conversations: ConversationServiceDep,
    messages: MessageServiceDep,
    pagination: PaginationDep,
) -> APIResponse[list[MessageResponse]]:
    """Return a page of a conversation's transcript."""
    await conversations.get_owned(conversation_id, user.id)
    page = await messages.paginate(conversation_id, pagination)
    return paginated_response(
        [messages.to_response(message) for message in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Messages retrieved.",
    )


@router.patch(
    "/messages/{message_id}",
    response_model=APIResponse[ChatResponse],
    summary="Edit a message and re-answer",
    description=(
        "Rewrites one of the signed-in user's own messages and produces a new "
        "reply to it.\n\n"
        "**Nothing is deleted.** The original body is kept in the message's "
        "`previous_versions`, and every assistant reply that followed is "
        "marked with `superseded_by_id` pointing at the new one — those "
        "replies answered a question that was never asked in that form.\n\n"
        "The prompt is rebuilt from the thread up to and including the edited "
        "message, so a superseded reply never conditions its own replacement.\n\n"
        "Only messages you wrote can be edited; an assistant reply is "
        "regenerated instead, and asking to edit one returns a 400."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND | error_responses(status.HTTP_400_BAD_REQUEST),
)
async def edit_message(
    message_id: Annotated[uuid.UUID, Path(description="Message identifier.")],
    payload: EditMessageRequest,
    user: ActiveUserDep,
    revisions: RevisionServiceDep,
    chat: ChatServiceDep,
) -> APIResponse[ChatResponse]:
    """Rewrite one of the caller's messages and re-answer it."""
    target = await revisions.prepare_edit(
        message_id=message_id, user_id=user.id, content=payload.content
    )
    result = await chat.rerun(
        user,
        target,
        model=payload.model,
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
    )
    return success_response(result, message="Message edited and re-answered.")


@router.post(
    "/messages/{conversation_id}/regenerate",
    response_model=APIResponse[ChatResponse],
    summary="Regenerate the last reply",
    description=(
        "Answers the most recent question again and returns the new reply.\n\n"
        "**The previous reply is kept**, marked with `superseded_by_id` "
        "pointing at the replacement, so a user can compare the two — which is "
        "usually why they regenerated in the first place.\n\n"
        "Raise `temperature` to get a genuinely different answer: at zero the "
        "model will mostly repeat itself.\n\n"
        "A conversation with no assistant reply yet returns a 409."
    ),
    responses=_UNAUTHORIZED | _NOT_FOUND | error_responses(status.HTTP_409_CONFLICT),
)
async def regenerate_reply(
    conversation_id: ConversationIdPath,
    user: ActiveUserDep,
    revisions: RevisionServiceDep,
    chat: ChatServiceDep,
    payload: RegenerateRequest | None = None,
) -> APIResponse[ChatResponse]:
    """Produce a fresh reply to the caller's most recent question."""
    options = payload or RegenerateRequest()
    target = await revisions.prepare_regeneration(conversation_id=conversation_id, user_id=user.id)
    result = await chat.rerun(
        user,
        target,
        model=options.model,
        temperature=options.temperature,
        max_tokens=options.max_tokens,
    )
    return success_response(result, message="Reply regenerated.")


@router.get(
    "/search",
    response_model=APIResponse[list[MessageSearchHit]],
    summary="Search my chats",
    description=(
        "Searches the signed-in user's messages, newest first, with pagination "
        "metadata in `meta.pagination`.\n\n"
        "Matching is case-insensitive and partial, over message bodies **and "
        "conversation titles** — someone searching `apartment` expects the "
        "thread they named “Apartment search” whether or not the word "
        "appears in a message.\n\n"
        "Each hit carries the conversation it belongs to, so a result list can "
        "be rendered without a lookup per row. Narrow with `conversation_id` "
        "or `role`."
    ),
    responses=_UNAUTHORIZED,
)
async def search_messages(
    q: Annotated[str, Query(min_length=1, max_length=200, description="Free-text term.")],
    user: ActiveUserDep,
    messages: MessageServiceDep,
    pagination: PaginationDep,
    conversation_id: Annotated[
        uuid.UUID | None, Query(description="Restrict to one conversation.")
    ] = None,
    role: Annotated[MessageRole | None, Query(description="Restrict to one author.")] = None,
) -> APIResponse[list[MessageSearchHit]]:
    """Search the caller's messages."""
    page = await messages.search_for_user(
        user.id, q, pagination, conversation_id=conversation_id, role=role
    )
    return paginated_response(
        [
            MessageSearchHit(
                message=messages.to_response(message),
                conversation_id=conversation.id,
                conversation_title=conversation.title,
            )
            for message, conversation in page.items
        ],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Search completed.",
    )


@router.get(
    "/usage",
    response_model=APIResponse[UsageSummaryResponse],
    summary="My model usage",
    description=(
        "Returns what the signed-in user has consumed: prompt, completion and "
        "total tokens, how many completions were run, an estimated cost in "
        "USD, and a per-model breakdown.\n\n"
        "Pass `days` to restrict the window to the last N days.\n\n"
        "**The cost is an estimate.** It is computed from configured "
        "per-million-token rates, which change without notice; the provider's "
        "own invoice is the only authority. It is here to show a user roughly "
        "what they are using, not to bill them."
    ),
    responses=_UNAUTHORIZED,
)
async def usage_summary(
    user: ActiveUserDep,
    usage: UsageServiceDep,
    days: Annotated[
        int | None, Query(ge=1, le=365, description="Restrict to the last N days.")
    ] = None,
) -> APIResponse[UsageSummaryResponse]:
    """Return the caller's model usage."""
    since = utc_now() - timedelta(days=days) if days else None
    summary = await usage.summary(user.id, since=since)
    return success_response(
        UsageSummaryResponse.model_validate(summary), message="Usage retrieved."
    )


__all__ = ["SSE_DONE_SENTINEL", "router"]
