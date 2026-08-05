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
        config: Settings | None = None,
    ) -> None:
        """Bind the service to its collaborators.

        Args:
            conversations: Conversation lifecycle and ownership.
            messages: Message persistence and transcript reading.
            groq: The AI provider client.
            prompts: Builder assembling the system prompt.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=conversations.session, config=config)
        self.conversations = conversations
        self.messages = messages
        self.groq = groq
        self.prompts = prompts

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
        reply = await self._persist_reply(turn, completion.content, usage, completion.model)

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
            reply = await self._persist_reply(turn, answer, usage, model)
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
        self, turn: ChatTurn, content: str, usage: TokenUsage, model: str
    ) -> Message:
        """Store the assistant's reply and bill its usage to the conversation.

        Args:
            turn: The turn being completed.
            content: The reply text.
            usage: Tokens consumed by the exchange.
            model: Model that produced the reply.

        Returns:
            The persisted reply.
        """
        completion_tokens = usage.completion_tokens or estimate_tokens(content)
        reply = await self.messages.add_assistant_message(
            turn.conversation.id, content, token_count=completion_tokens
        )
        await self.conversations.record_exchange(
            turn.conversation,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
            when=utc_now(),
        )
        return reply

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
