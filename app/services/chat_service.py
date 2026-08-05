"""Chat orchestration.

Ties the pieces of one turn together: resolve or create the conversation,
persist the user's message, assemble the prompt, call the provider, persist the
reply and update the conversation's running token totals.

The service knows nothing about HTTP. The streaming path is an async generator
of typed events, which the route renders as server-sent events.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.core.config import Settings
from app.core.exceptions import AIUnavailableError, QuerylyError
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user import User
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    StreamDeltaEvent,
    StreamDoneEvent,
    StreamErrorEvent,
    StreamStartEvent,
    TokenUsageResponse,
)
from app.services.base import BaseService
from app.services.conversation_service import ConversationService
from app.services.groq_service import ChatMessage, GroqService
from app.services.message_service import MessageService
from app.services.prompts import PromptContext, SystemPromptBuilder
from app.services.revision_service import RevisionService, RevisionTarget
from app.services.usage_service import UsageService
from app.utils.datetime_utils import utc_now
from app.utils.tokens import TokenUsage, estimate_tokens

#: Events the streaming path emits, in order.
type StreamEvent = StreamStartEvent | StreamDeltaEvent | StreamDoneEvent | StreamErrorEvent


@dataclass(slots=True)
class ChatTurn:
    """State shared by the two halves of a streamed turn.

    Attributes:
        conversation: Thread the exchange belongs to.
        user_message: The persisted user message.
        prompt: The full prompt sent to the provider.
        created: Whether this turn started a new conversation.
        model: Model the turn will use.
    """

    conversation: Conversation
    user_message: Message
    prompt: list[ChatMessage]
    created: bool
    model: str


class ChatService(BaseService):
    """Runs one turn of a conversation, in blocking or streaming form."""

    def __init__(
        self,
        *,
        conversations: ConversationService,
        messages: MessageService,
        groq: GroqService,
        prompts: SystemPromptBuilder,
        usage: UsageService | None = None,
        revisions: RevisionService | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            conversations: Conversation lifecycle and ownership.
            messages: Message persistence and transcript reading.
            groq: The AI provider client.
            prompts: Builder assembling the system prompt.
            usage: Ledger the turn's consumption is written to. Optional: a
                turn must not fail because accounting is unavailable, so a
                service built without one still completes, just unbilled.
            revisions: Service handling edits and regeneration. Required only
                by :meth:`rerun`.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=conversations.session, config=config)
        self.conversations = conversations
        self.messages = messages
        self.groq = groq
        self.prompts = prompts
        self.usage = usage
        self.revisions = revisions

    # ------------------------------------------------------------------
    # Blocking turn
    # ------------------------------------------------------------------
    async def send(
        self, user: User, request: ChatRequest, *, context: PromptContext | None = None
    ) -> ChatResponse:
        """Run one turn and return the complete reply.

        Args:
            user: The signed-in account.
            request: The validated chat request.
            context: Optional prompt context carrying extra grounding.

        Returns:
            The reply, the two persisted messages and the turn's token usage.

        Raises:
            AIUnavailableError: If no AI provider is configured.
            ConversationNotFoundError: If a named conversation is unreachable.
            AITimeoutError: If the provider did not answer in time.
            AIRateLimitError: If the provider's rate limit was hit.
            AIProviderError: If the provider rejected or failed the request.
        """
        turn = await self.prepare(user, request, context=context)

        completion = await self.groq.complete(
            turn.prompt,
            model=turn.model,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
        usage = completion.usage
        reply = await self._persist_reply(
            turn, completion.content, usage, completion.model, latency_ms=completion.latency_ms
        )

        self.log.info(
            "Chat turn done (conversation={}, model={}, total_tokens={}, latency={:.0f}ms)",
            turn.conversation.id,
            completion.model,
            usage.total_tokens,
            completion.latency_ms,
        )
        return ChatResponse(
            conversation_id=turn.conversation.id,
            title=turn.conversation.title,
            message=self.messages.to_response(reply),
            user_message=self.messages.to_response(turn.user_message),
            model=completion.model,
            usage=TokenUsageResponse(**usage.as_dict()),
            finish_reason=completion.finish_reason,
            latency_ms=completion.latency_ms,
            created=turn.created,
        )

    # ------------------------------------------------------------------
    # Streamed turn
    # ------------------------------------------------------------------
    async def stream(
        self, user: User, request: ChatRequest, *, context: PromptContext | None = None
    ) -> AsyncIterator[StreamEvent]:
        """Run one turn, emitting events as the reply is produced.

        The user's message and the conversation are persisted before the first
        token is emitted, so a client that disconnects mid-stream still leaves a
        coherent transcript. Whatever text arrived before a mid-stream failure
        is persisted too, and the failure is reported as a final ``error``
        event — the response has already begun, so its status code cannot
        change.

        Args:
            user: The signed-in account.
            request: The validated chat request.
            context: Optional prompt context carrying extra grounding.

        Yields:
            A ``start`` event, zero or more ``delta`` events, and exactly one
            terminal ``done`` or ``error`` event.
        """
        turn = await self.prepare(user, request, context=context)
        yield StreamStartEvent(
            conversation_id=turn.conversation.id,
            title=turn.conversation.title,
            model=turn.model,
            created=turn.created,
            user_message_id=turn.user_message.id,
        )

        collected: list[str] = []
        usage = TokenUsage(estimated=True)
        model = turn.model
        finish_reason: str | None = None
        failure: QuerylyError | None = None
        started = time.perf_counter()

        try:
            async for chunk in self.groq.stream(
                turn.prompt,
                model=turn.model,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
            ):
                if chunk.model:
                    model = chunk.model
                if chunk.done:
                    usage = chunk.usage or usage
                    finish_reason = chunk.finish_reason
                    continue
                if chunk.delta:
                    collected.append(chunk.delta)
                    yield StreamDeltaEvent(content=chunk.delta)
        except QuerylyError as exc:
            failure = exc
            self.log.warning(
                "Chat stream failed mid-flight (conversation={}): {}",
                turn.conversation.id,
                exc.error_code.value,
            )

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        answer = "".join(collected)
        if answer:
            reply = await self._persist_reply(turn, answer, usage, model, latency_ms=latency_ms)
        else:
            reply = None

        if failure is not None:
            yield StreamErrorEvent(code=failure.error_code.value, message=failure.message)
            return

        self.log.info(
            "Chat stream done (conversation={}, model={}, chars={}, total_tokens={})",
            turn.conversation.id,
            model,
            len(answer),
            usage.total_tokens,
        )
        yield StreamDoneEvent(
            conversation_id=turn.conversation.id,
            message_id=reply.id if reply else turn.user_message.id,
            model=model,
            usage=TokenUsageResponse(**usage.as_dict()),
            finish_reason=finish_reason,
            latency_ms=latency_ms,
        )

    # ------------------------------------------------------------------
    # Shared steps
    # ------------------------------------------------------------------
    async def prepare(
        self, user: User, request: ChatRequest, *, context: PromptContext | None = None
    ) -> ChatTurn:
        """Resolve the conversation, store the user's message and build the prompt.

        Args:
            user: The signed-in account.
            request: The validated chat request.
            context: Prompt context to compose the system message from. Callers
                that have gathered extra grounding — web-search results, and
                later maps or business data — pass it here; omitting it yields
                the plain conversational prompt.

        Returns:
            The state both turn styles need.

        Raises:
            AIUnavailableError: If no AI provider is configured.
            ConversationNotFoundError: If a named conversation is unreachable.
        """
        if not self.groq.is_available:
            raise AIUnavailableError()

        conversation, created = await self.conversations.resolve_or_create(
            user.id,
            request.conversation_id,
            title=request.title,
            first_message=request.message,
        )

        # The history is read before the new message is stored, so the prompt
        # ends with exactly one copy of it. Activity is stamped once, when the
        # reply is billed — every round-trip here delays the first token.
        history = await self.messages.context_window(conversation.id)
        user_message = await self.messages.add_user_message(
            conversation.id, request.message, token_count=estimate_tokens(request.message)
        )

        prompt_context = context or PromptContext(user=user)
        prompt_context.user = prompt_context.user or user
        prompt: list[ChatMessage] = [
            self.prompts.as_message(prompt_context),
            *history,
            {"role": "user", "content": request.message},
        ]
        return ChatTurn(
            conversation=conversation,
            user_message=user_message,
            prompt=prompt,
            created=created,
            model=request.model or self.groq.default_model,
        )

    async def _persist_reply(
        self,
        turn: ChatTurn,
        content: str,
        usage: TokenUsage,
        model: str,
        *,
        latency_ms: float | None = None,
    ) -> Message:
        """Store the assistant's reply and bill its usage to the conversation.

        Args:
            turn: The turn being completed.
            content: The reply text.
            usage: Tokens consumed by the exchange.
            model: Model that produced the reply.
            latency_ms: How long the provider took, for the ledger.

        Returns:
            The persisted reply.
        """
        completion_tokens = usage.completion_tokens or estimate_tokens(content)
        reply = await self.messages.add_assistant_message(
            turn.conversation.id,
            content,
            token_count=completion_tokens,
            latency_ms=int(latency_ms) if latency_ms is not None else None,
            model=model,
        )
        await self.conversations.record_exchange(
            turn.conversation,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
            when=utc_now(),
        )
        await self._record_usage(turn, usage, model, latency_ms=latency_ms)
        return reply

    async def _record_usage(
        self,
        turn: ChatTurn,
        usage: TokenUsage,
        model: str,
        *,
        latency_ms: float | None,
    ) -> None:
        """Write the turn to the usage ledger, tolerating a failure.

        Accounting must never fail a turn the user already paid for in
        latency: the reply is persisted by this point, and losing a ledger row
        understates a total, whereas raising here would lose the answer.

        Args:
            turn: The completed turn.
            usage: Tokens consumed.
            model: Model that served it.
            latency_ms: How long the provider took.
        """
        if self.usage is None:
            return
        try:
            await self.usage.record(
                user_id=turn.conversation.user_id,
                conversation_id=turn.conversation.id,
                model=model,
                usage=usage,
                latency_ms=latency_ms,
            )
        except Exception:
            self.log.opt(exception=True).warning(
                "Could not record usage for conversation {}", turn.conversation.id
            )

    # ------------------------------------------------------------------
    # Re-running a turn
    # ------------------------------------------------------------------
    async def rerun(
        self,
        user: User,
        target: RevisionTarget,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: PromptContext | None = None,
    ) -> ChatResponse:
        """Answer a question again, replacing the reply that stood before.

        Used by both editing and regeneration: the difference between them is
        which message ends the prompt, and that has already been settled by
        :class:`~app.services.revision_service.RevisionService`.

        The prompt is rebuilt from the thread **up to and including** the target
        message, so a superseded reply never conditions its own replacement —
        feeding the old answer back in is the surest way to get it again.

        Args:
            user: The signed-in account.
            target: The message to re-answer and the replies it retires.
            model: Model override for this run.
            temperature: Sampling temperature override.
            max_tokens: Cap on the reply length.
            context: Optional prompt context carrying extra grounding.

        Returns:
            The new reply, with the turn's usage.

        Raises:
            AIUnavailableError: If no AI provider is configured.
            RuntimeError: If the service was built without a revision service.
        """
        if not self.groq.is_available:
            raise AIUnavailableError()
        if self.revisions is None:
            raise RuntimeError("ChatService was created without a revision service.")

        history = await self.messages.context_window(
            target.conversation.id, until=target.message.created_at
        )
        prompt_context = context or PromptContext(user=user)
        prompt_context.user = prompt_context.user or user
        prompt: list[ChatMessage] = [
            self.prompts.as_message(prompt_context),
            *history,
        ]

        turn = ChatTurn(
            conversation=target.conversation,
            user_message=target.message,
            prompt=prompt,
            created=False,
            model=model or target.conversation.model or self.groq.default_model,
        )

        completion = await self.groq.complete(
            turn.prompt, model=turn.model, temperature=temperature, max_tokens=max_tokens
        )
        reply = await self._persist_reply(
            turn,
            completion.content,
            completion.usage,
            completion.model,
            latency_ms=completion.latency_ms,
        )
        await self.revisions.link_replacement(target.superseded, reply)

        self.log.info(
            "Re-ran turn in conversation {} ({} reply(ies) superseded)",
            target.conversation.id,
            len(target.superseded),
        )
        return ChatResponse(
            conversation_id=target.conversation.id,
            title=target.conversation.title,
            message=self.messages.to_response(reply),
            user_message=self.messages.to_response(target.message),
            model=completion.model,
            usage=TokenUsageResponse(**completion.usage.as_dict()),
            finish_reason=completion.finish_reason,
            latency_ms=completion.latency_ms,
            created=False,
        )

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    async def usage_summary(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return the tokens a user has consumed across all conversations.

        Args:
            user_id: Account to summarise.

        Returns:
            A mapping with the ``total_tokens`` counter.
        """
        return {"total_tokens": await self.conversations.total_tokens(user_id)}


__all__ = ["ChatService", "ChatTurn", "StreamEvent"]
