"""Editing a message and regenerating a reply.

Both operations rewrite history, and the rule they share is that **nothing is
thrown away**. Editing a question keeps what was originally asked; regenerating
an answer keeps the answer it replaced. A transcript that silently rewrote
itself would make a conversation impossible to audit and would lose the very
comparison a user regenerates in order to make.

Superseded replies stay in the thread but are marked: each points at the
generation that replaced it through ``superseded_by_id``, so a client can show
the newest by default and offer the earlier attempts behind it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from app.common.enums import MessageRole
from app.core.config import Settings
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.logging import get_logger
from app.models.conversation import Conversation
from app.models.message import Message
from app.repositories.message_repository import MessageRepository
from app.services.base import BaseService
from app.services.conversation_service import ConversationService

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RevisionTarget:
    """A message that is about to be rewritten, and its thread.

    Attributes:
        conversation: Thread the message belongs to.
        message: The message being edited or replaced.
        superseded: Replies that this rewrite invalidates.
    """

    conversation: Conversation
    message: Message
    superseded: tuple[Message, ...]


class RevisionService(BaseService):
    """Prepares a thread for a re-run and records what was replaced."""

    def __init__(
        self,
        *,
        messages: MessageRepository,
        conversations: ConversationService,
        config: Settings | None = None,
    ) -> None:
        """Bind the collaborators the service rewrites through.

        Args:
            messages: Repository over messages.
            conversations: Conversation lifecycle and ownership.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=messages.session, config=config)
        self.messages = messages
        self.conversations = conversations

    # ------------------------------------------------------------------
    # Editing a question
    # ------------------------------------------------------------------
    async def prepare_edit(
        self, *, message_id: uuid.UUID, user_id: uuid.UUID, content: str
    ) -> RevisionTarget:
        """Rewrite a user message and detach everything that followed it.

        The replies after an edited question answered a question that was never
        asked in that form, so they are marked superseded rather than left in
        place. They stay in the table — an edit is not a deletion.

        Args:
            message_id: Message to edit.
            user_id: Account that must own the conversation.
            content: The new body.

        Returns:
            The thread, the edited message and the replies it invalidated.

        Raises:
            NotFoundError: If the message is missing or owned by someone else.
            BadRequestError: If the message is not one the user wrote — an
                assistant reply is regenerated, not edited.
        """
        message = await self._owned(message_id, user_id)
        if message.role is not MessageRole.USER:
            raise BadRequestError(
                "Only your own messages can be edited. Use regenerate to produce a different reply."
            )

        conversation = await self.conversations.get_owned(message.conversation_id, user_id)
        following = await self.messages.list_after(message)

        message.apply_edit(content)
        superseded = self._replies_to_retire(following)
        await self.session.flush()

        self.log.info(
            "Edited message {} in conversation {}; {} reply(ies) superseded",
            message_id,
            conversation.id,
            len(superseded),
        )
        return RevisionTarget(
            conversation=conversation, message=message, superseded=tuple(superseded)
        )

    # ------------------------------------------------------------------
    # Regenerating an answer
    # ------------------------------------------------------------------
    async def prepare_regeneration(
        self, *, conversation_id: uuid.UUID, user_id: uuid.UUID
    ) -> RevisionTarget:
        """Find the question to re-answer and retire the current reply.

        Args:
            conversation_id: Thread to regenerate the last reply in.
            user_id: Account that must own it.

        Returns:
            The thread, the question being re-answered and the retired reply.

        Raises:
            ConversationNotFoundError: If the thread is unreachable.
            ConflictError: If the thread has no reply to regenerate.
        """
        conversation = await self.conversations.get_owned(conversation_id, user_id)
        reply = await self.messages.latest_assistant(conversation_id)

        if reply is None:
            raise ConflictError("This conversation has no assistant reply to regenerate yet.")

        question = await self._question_before(reply)
        if question is None:
            raise ConflictError("The reply to regenerate has no question before it in the thread.")

        return RevisionTarget(conversation=conversation, message=question, superseded=(reply,))

    async def link_replacement(self, superseded: tuple[Message, ...], replacement: Message) -> None:
        """Point every retired reply at the one that replaced it.

        Done after the new reply exists, because the link is a foreign key and
        cannot be written before its target.

        Args:
            superseded: Replies that were retired.
            replacement: The reply that now stands.
        """
        for message in superseded:
            message.superseded_by_id = replacement.id
        if superseded:
            await self.session.flush()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _owned(self, message_id: uuid.UUID, user_id: uuid.UUID) -> Message:
        """Return a message owned by the caller, or fail.

        Raises:
            NotFoundError: If the message is missing or owned by someone else.
        """
        message = await self.messages.get_owned(message_id, user_id)
        if message is None:
            raise NotFoundError("The requested message was not found.")
        return message

    async def _question_before(self, reply: Message) -> Message | None:
        """Return the user message a reply was answering.

        Args:
            reply: The assistant message.

        Returns:
            The preceding user message, or ``None`` when there is none.
        """
        earlier = await self.messages.list_for_conversation(reply.conversation_id)
        for message in reversed(list(earlier)):
            if message.created_at < reply.created_at and message.role is MessageRole.USER:
                return message
        return None

    @staticmethod
    def _replies_to_retire(messages: Sequence[Message]) -> list[Message]:
        """Return the assistant replies an edit invalidates.

        Only assistant messages are retired. A user message that followed an
        edit is something the user actually said, and retiring it would lose
        their words rather than the model's.

        One already pointing at a replacement is left alone: it was retired by
        an earlier edit, and re-pointing it would rewrite that history.

        Args:
            messages: Messages that came after the edited one.

        Returns:
            The replies to retire. They are linked to their replacement by
            :meth:`link_replacement`, once that reply exists to point at.
        """
        return [
            message
            for message in messages
            if message.role is MessageRole.ASSISTANT and message.superseded_by_id is None
        ]


__all__ = ["RevisionService", "RevisionTarget"]
