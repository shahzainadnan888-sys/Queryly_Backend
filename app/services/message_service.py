"""Message persistence and transcript reading."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from app.common.enums import MessageRole
from app.core.config import Settings
from app.models.message import Message
from app.repositories.message_repository import MessageRepository
from app.schemas.message import MessageResponse
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.groq_service import ChatMessage


class MessageService(BaseService):
    """Stores and reads the messages of a conversation."""

    def __init__(self, *, messages: MessageRepository, config: Settings | None = None) -> None:
        """Bind the service to the message repository.

        Args:
            messages: Repository owning message persistence.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=messages.session, config=config)
        self.messages = messages

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    async def add_user_message(
        self, conversation_id: uuid.UUID, content: str, *, token_count: int = 0
    ) -> Message:
        """Store a message written by the user.

        Args:
            conversation_id: Conversation the message belongs to.
            content: Message body.
            token_count: Tokens attributed to the message.

        Returns:
            The persisted message.
        """
        return await self.messages.add_to_conversation(
            conversation_id, role=MessageRole.USER, content=content, token_count=token_count
        )

    async def add_assistant_message(
        self, conversation_id: uuid.UUID, content: str, *, token_count: int = 0
    ) -> Message:
        """Store a reply produced by the model.

        Args:
            conversation_id: Conversation the message belongs to.
            content: Reply body.
            token_count: Tokens attributed to the reply.

        Returns:
            The persisted message.
        """
        return await self.messages.add_to_conversation(
            conversation_id,
            role=MessageRole.ASSISTANT,
            content=content,
            token_count=token_count,
        )

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def context_window(
        self, conversation_id: uuid.UUID, *, limit: int | None = None
    ) -> list[ChatMessage]:
        """Return recent messages in the shape the provider expects.

        Only a bounded tail of the transcript is replayed, so a long-running
        conversation cannot grow the prompt without limit.

        Args:
            conversation_id: Conversation to read.
            limit: Number of messages to replay. Defaults to the configured
                context window.

        Returns:
            Chat messages, oldest first.
        """
        window = limit or self.settings.CHAT_CONTEXT_MESSAGE_LIMIT
        history = await self.messages.latest(conversation_id, limit=window)
        return [{"role": message.role.value, "content": message.content} for message in history]

    async def paginate(self, conversation_id: uuid.UUID, params: PaginationParams) -> Page[Message]:
        """Return a page of a conversation's transcript.

        Args:
            conversation_id: Conversation to read.
            params: Validated pagination parameters.

        Returns:
            A page of messages, oldest first by default.
        """
        return await self.messages.paginate_for_conversation(conversation_id, params)

    async def count(self, conversation_id: uuid.UUID) -> int:
        """Return how many messages a conversation holds."""
        return await self.messages.count_for_conversation(conversation_id)

    async def counts_for(self, conversation_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Return the message count of each given conversation.

        Counting in one query keeps listing a page of conversations to two
        round-trips rather than one per row.

        Args:
            conversation_ids: Conversations to count.

        Returns:
            A mapping of conversation id to message count.
        """
        if not conversation_ids:
            return {}
        from app.repositories.conversation_repository import ConversationRepository

        return await ConversationRepository(self.session).message_counts(list(conversation_ids))

    @staticmethod
    def to_response(message: Message) -> MessageResponse:
        """Render a stored message for the API."""
        return MessageResponse.model_validate(message)


__all__ = ["MessageService"]
