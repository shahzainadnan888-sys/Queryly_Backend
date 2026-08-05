"""Data access for :class:`~app.models.message.Message`."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, ClassVar

from sqlalchemy import func, select

from app.common.enums import MessageRole
from app.models.conversation import Conversation
from app.models.message import Message
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams


class MessageRepository(BaseRepository[Message]):
    """Queries scoped to the messages of a conversation.

    Messages read in chronological order (oldest first) because a transcript is
    consumed top to bottom, which is the opposite of the newest-first default
    used elsewhere.
    """

    model = Message
    searchable_fields: ClassVar[tuple[str, ...]] = ("content",)
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "token_count", "role"}
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "conversation_id",
        "role",
        "created_at",
    }
    default_order_desc: ClassVar[bool] = False

    async def list_for_conversation(
        self,
        conversation_id: uuid.UUID,
        *,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[Message]:
        """Return a conversation's messages in chronological order.

        Args:
            conversation_id: Conversation whose transcript to read.
            limit: Optional maximum number of messages.
            offset: Optional number of messages to skip.

        Returns:
            The messages, oldest first.
        """
        return await self.list(
            filters={"conversation_id": conversation_id}, limit=limit, offset=offset
        )

    async def paginate_for_conversation(
        self, conversation_id: uuid.UUID, params: PaginationParams
    ) -> Page[Message]:
        """Return a page of a conversation's messages.

        Args:
            conversation_id: Conversation whose transcript to read.
            params: Validated pagination parameters.

        Returns:
            A page of messages.
        """
        return await self.paginate(params, filters={"conversation_id": conversation_id})

    async def latest(self, conversation_id: uuid.UUID, limit: int = 20) -> Sequence[Message]:
        """Return the most recent messages of a conversation, oldest first.

        The window is selected newest-first for efficiency and then reversed so
        that the caller receives a readable transcript slice.

        Args:
            conversation_id: Conversation whose tail to read.
            limit: Maximum number of messages to return.

        Returns:
            Up to ``limit`` messages, in chronological order.
        """
        statement = (
            self._select()
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return list(reversed(result.scalars().all()))

    async def last_message(self, conversation_id: uuid.UUID) -> Message | None:
        """Return the most recent message of a conversation, if any."""
        messages = await self.latest(conversation_id, limit=1)
        return messages[0] if messages else None

    async def add_to_conversation(
        self,
        conversation_id: uuid.UUID,
        *,
        role: MessageRole,
        content: str,
        token_count: int = 0,
    ) -> Message:
        """Append a message to a conversation.

        Args:
            conversation_id: Target conversation.
            role: Author of the message.
            content: Message body.
            token_count: Tokens attributed to the message.

        Returns:
            The persisted message.
        """
        return await self.create(
            conversation_id=conversation_id,
            role=role,
            content=content,
            token_count=token_count,
        )

    async def bulk_add(
        self, conversation_id: uuid.UUID, messages: Sequence[dict[str, Any]]
    ) -> Sequence[Message]:
        """Append several messages to a conversation in one flush.

        Args:
            conversation_id: Target conversation, applied to every row.
            messages: Message payloads, each carrying at least ``role`` and
                ``content``.

        Returns:
            The persisted messages.
        """
        rows = [dict(message) | {"conversation_id": conversation_id} for message in messages]
        return await self.bulk_create(rows)

    async def count_for_conversation(self, conversation_id: uuid.UUID) -> int:
        """Return how many messages a conversation holds."""
        return await self.count(filters={"conversation_id": conversation_id})

    async def total_tokens(self, conversation_id: uuid.UUID) -> int:
        """Return the sum of the token counts recorded on a conversation.

        Args:
            conversation_id: Conversation to total.

        Returns:
            The token total, or ``0`` when the conversation is empty.
        """
        statement = select(func.coalesce(func.sum(Message.token_count), 0)).where(
            Message.conversation_id == conversation_id
        )
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def count_by_role(self, conversation_id: uuid.UUID) -> dict[MessageRole, int]:
        """Return the number of messages per role within a conversation.

        Args:
            conversation_id: Conversation to summarise.

        Returns:
            A mapping of role to message count, omitting unused roles.
        """
        statement = (
            select(Message.role, func.count(Message.id))
            .where(Message.conversation_id == conversation_id)
            .group_by(Message.role)
        )
        result = await self.session.execute(statement)
        return {MessageRole(row[0]): int(row[1]) for row in result.all()}

    async def count_for_user(self, user_id: uuid.UUID) -> int:
        """Return how many messages a user holds across every conversation.

        Args:
            user_id: Owner whose messages to count.

        Returns:
            The message count.
        """
        statement = (
            select(func.count(Message.id))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Conversation.user_id == user_id)
        )
        result = await self.session.execute(statement)
        return int(result.scalar_one())

    async def count_by_role_for_user(self, user_id: uuid.UUID) -> dict[MessageRole, int]:
        """Return the number of messages per role across a user's threads.

        Args:
            user_id: Owner whose messages to summarise.

        Returns:
            A mapping of role to message count, omitting unused roles.
        """
        statement = (
            select(Message.role, func.count(Message.id))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Conversation.user_id == user_id)
            .group_by(Message.role)
        )
        result = await self.session.execute(statement)
        return {MessageRole(row[0]): int(row[1]) for row in result.all()}

    async def delete_for_conversation(self, conversation_id: uuid.UUID) -> int:
        """Delete every message of a conversation and return the row count."""
        return await self.delete_where(conversation_id=conversation_id)


__all__ = ["MessageRepository"]
