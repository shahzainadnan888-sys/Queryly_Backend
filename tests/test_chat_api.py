"""End-to-end tests for the AI chat endpoints.

The provider is stubbed: these tests assert the module's own behaviour —
persistence, ownership, pagination, streaming framing and error mapping —
without spending tokens or depending on what a model happens to say. The Groq
client itself is exercised separately against the live API.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set, since PostgreSQL and Redis are
real:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_chat_api.py
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.dependencies import get_ai_client
from app.core.exceptions import AIRateLimitError, AITimeoutError
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.services.groq_service import ChatMessage, CompletionChunk, CompletionResult
from app.utils.tokens import TokenUsage
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the chat integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
CHAT = "/api/v1/chat"
REPLY = "An index is a lookup structure that speeds up reads."
MODEL = "llama-3.3-70b-versatile"


class StubGroqService:
    """A deterministic stand-in for the Groq client.

    Records the prompts it is given so tests can assert what the chat service
    actually sent, and can be told to fail in the ways the provider does.
    """

    def __init__(self) -> None:
        """Start available, answering with the canned reply."""
        self.is_available = True
        self.default_model = MODEL
        self.reply = REPLY
        self.error: Exception | None = None
        self.error_after_chunks: int | None = None
        self.prompts: list[list[ChatMessage]] = []
        self.usage = TokenUsage(prompt_tokens=42, completion_tokens=12, total_tokens=54)

    async def complete(self, messages: Sequence[ChatMessage], **kwargs: Any) -> CompletionResult:
        """Return the canned reply, or raise the configured error."""
        self.prompts.append(list(messages))
        if self.error is not None:
            raise self.error
        return CompletionResult(
            content=self.reply,
            model=kwargs.get("model") or self.default_model,
            usage=self.usage,
            finish_reason="stop",
            latency_ms=12.5,
        )

    async def stream(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> AsyncIterator[CompletionChunk]:
        """Yield the canned reply word by word."""
        self.prompts.append(list(messages))
        if self.error is not None and self.error_after_chunks is None:
            raise self.error

        model = kwargs.get("model") or self.default_model
        words = self.reply.split(" ")
        for index, word in enumerate(words):
            if self.error_after_chunks is not None and index >= self.error_after_chunks:
                raise self.error  # type: ignore[misc]
            suffix = "" if index == len(words) - 1 else " "
            yield CompletionChunk(delta=f"{word}{suffix}", model=model)

        yield CompletionChunk(done=True, model=model, usage=self.usage, finish_reason="stop")


@pytest_asyncio.fixture(scope="session")
async def infrastructure() -> AsyncIterator[None]:
    """Open the database and cache connections for the whole session."""
    await init_database()
    await init_redis()
    yield
    await close_redis()
    await close_database()


@pytest_asyncio.fixture
async def session(infrastructure: None) -> AsyncIterator[AsyncSession]:
    """Yield a session whose writes are rolled back when the test ends."""
    async with db_manager.engine.connect() as connection:
        transaction = await connection.begin()
        db_session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield db_session
        finally:
            await db_session.close()
            await transaction.rollback()


@pytest.fixture
def groq() -> StubGroqService:
    """Return the stub provider injected into the application."""
    return StubGroqService()


@pytest_asyncio.fixture
async def client(session: AsyncSession, groq: StubGroqService) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session and the stub provider.

    The streaming endpoint opens its own session in production, because the
    request-scoped one is closed before the response body is sent. Overriding
    the session factory points that path at the same rolled-back session, so a
    streamed turn is observable and leaves nothing behind.
    """
    from app.main import create_application

    @asynccontextmanager
    async def test_session_scope() -> AsyncIterator[AsyncSession]:
        """Yield the shared test session without closing it."""
        yield session

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_session_factory] = lambda: test_session_scope
    application.dependency_overrides[get_ai_client] = lambda: groq

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the auth keys a test wrote to Redis."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("auth:revoked", "auth:reset"):
        keys = [key async for key in cache.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await cache.delete(*keys)


async def register(client: AsyncClient) -> dict[str, Any]:
    """Register an account and return its token pair and profile."""
    suffix = uuid.uuid4().hex[:12]
    response = await client.post(
        f"{AUTH}/register",
        json={
            "email": f"{suffix}@queryly-test.dev",
            "username": f"user_{suffix}",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def bearer(token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {token}"}


async def send(client: AsyncClient, token: str, message: str, **extra: Any) -> dict[str, Any]:
    """Send one chat message and return the envelope data."""
    response = await client.post(CHAT, headers=bearer(token), json={"message": message, **extra})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def parse_sse(body: str) -> list[dict[str, Any]]:
    """Decode an event stream into its JSON payloads, ignoring the sentinel."""
    events: list[dict[str, Any]] = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line.removeprefix("data: ").strip()
        if payload == "[DONE]":
            continue
        events.append(json.loads(payload))
    return events


class TestNewChat:
    """A message with no conversation id starts a conversation."""

    async def test_it_returns_the_reply(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            CHAT, headers=bearer(account["access_token"]), json={"message": "What is an index?"}
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["message"]["content"] == REPLY
        assert data["message"]["role"] == "assistant"
        assert data["user_message"]["content"] == "What is an index?"
        assert data["created"] is True
        assert data["model"] == MODEL

    async def test_the_title_is_derived_from_the_message(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await send(client, account["access_token"], "Explain database indexes please")

        assert data["title"] == "Explain database indexes please"

    async def test_a_long_message_yields_a_truncated_title(self, client: AsyncClient) -> None:
        account = await register(client)
        config = get_settings()

        data = await send(client, account["access_token"], "word " * 80)

        assert len(data["title"]) <= config.CHAT_TITLE_LENGTH

    async def test_an_explicit_title_is_honoured(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await send(client, account["access_token"], "Hello", title="My thread")

        assert data["title"] == "My thread"

    async def test_both_messages_are_persisted(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)

        data = await send(client, account["access_token"], "Hello")

        stored = await MessageRepository(session).list_for_conversation(
            uuid.UUID(data["conversation_id"])
        )
        assert [message.role.value for message in stored] == ["user", "assistant"]

    async def test_usage_is_billed_to_the_conversation(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)

        data = await send(client, account["access_token"], "Hello")

        assert data["usage"] == {
            "prompt_tokens": 42,
            "completion_tokens": 12,
            "total_tokens": 54,
            "estimated": False,
        }
        conversation = await ConversationRepository(session).get(uuid.UUID(data["conversation_id"]))
        assert conversation.prompt_tokens == 42
        assert conversation.completion_tokens == 12
        assert conversation.total_tokens == 54
        assert conversation.model == MODEL
        assert conversation.last_message_at is not None

    async def test_the_prompt_leads_with_the_system_message(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)

        await send(client, account["access_token"], "Hello")

        prompt = groq.prompts[-1]
        assert prompt[0]["role"] == "system"
        assert "Queryly" in prompt[0]["content"]
        assert prompt[-1] == {"role": "user", "content": "Hello"}

    async def test_model_parameters_can_be_overridden(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)

        data = await send(
            client,
            account["access_token"],
            "Hello",
            model="llama-3.1-8b-instant",
            temperature=0.1,
            max_tokens=64,
        )

        assert data["model"] == "llama-3.1-8b-instant"

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.post(CHAT, json={"message": "Hello"})).status_code == 401

    @pytest.mark.parametrize("message", ["", "   "])
    async def test_an_empty_message_is_rejected(self, client: AsyncClient, message: str) -> None:
        account = await register(client)

        response = await client.post(
            CHAT, headers=bearer(account["access_token"]), json={"message": message}
        )

        assert response.status_code == 422


class TestContinueChat:
    """A conversation id continues an existing thread."""

    async def test_the_thread_is_reused(self, client: AsyncClient) -> None:
        account = await register(client)
        first = await send(client, account["access_token"], "First")

        second = await send(
            client,
            account["access_token"],
            "Second",
            conversation_id=first["conversation_id"],
        )

        assert second["conversation_id"] == first["conversation_id"]
        assert second["created"] is False

    async def test_history_is_replayed_to_the_model(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)
        first = await send(client, account["access_token"], "First")

        await send(
            client, account["access_token"], "Second", conversation_id=first["conversation_id"]
        )

        prompt = groq.prompts[-1]
        contents = [message["content"] for message in prompt]
        assert contents.count("Second") == 1
        assert "First" in contents
        assert REPLY in contents

    async def test_usage_accumulates(self, client: AsyncClient, session: AsyncSession) -> None:
        account = await register(client)
        first = await send(client, account["access_token"], "First")
        await send(
            client, account["access_token"], "Second", conversation_id=first["conversation_id"]
        )

        conversation = await ConversationRepository(session).get(
            uuid.UUID(first["conversation_id"])
        )
        assert conversation.total_tokens == 108

    async def test_another_users_thread_is_not_found(self, client: AsyncClient) -> None:
        owner = await register(client)
        thread = await send(client, owner["access_token"], "Mine")
        intruder = await register(client)

        response = await client.post(
            CHAT,
            headers=bearer(intruder["access_token"]),
            json={"message": "Yours", "conversation_id": thread["conversation_id"]},
        )

        assert response.status_code == 404
        assert response.json()["meta"]["error"]["code"] == "conversation_not_found"

    async def test_an_unknown_thread_is_not_found(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            CHAT,
            headers=bearer(account["access_token"]),
            json={"message": "Hello", "conversation_id": str(uuid.uuid4())},
        )

        assert response.status_code == 404


class TestStreaming:
    """The streaming endpoint emits server-sent events."""

    async def test_the_event_sequence(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "What is an index?"},
        )

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(response.text)
        assert events[0]["event"] == "start"
        assert events[-1]["event"] == "done"
        assert {event["event"] for event in events[1:-1]} == {"delta"}

    async def test_the_deltas_reassemble_into_the_reply(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Hello"},
        )

        deltas = [e["content"] for e in parse_sse(response.text) if e["event"] == "delta"]
        assert len(deltas) > 1
        assert "".join(deltas) == REPLY

    async def test_the_stream_closes_with_the_sentinel(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        assert response.text.rstrip().endswith("data: [DONE]")

    async def test_the_start_event_identifies_the_conversation(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        start = parse_sse(response.text)[0]
        assert uuid.UUID(start["conversation_id"])
        assert start["created"] is True
        assert start["model"] == MODEL
        assert uuid.UUID(start["user_message_id"])

    async def test_the_streamed_reply_is_persisted(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )
        done = parse_sse(response.text)[-1]

        detail = await client.get(
            f"{CHAT}/conversations/{done['conversation_id']}",
            headers=bearer(account["access_token"]),
        )
        messages = detail.json()["data"]["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[1]["content"] == REPLY

    async def test_the_done_event_reports_usage(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        done = parse_sse(response.text)[-1]
        assert done["usage"]["total_tokens"] == 54
        assert uuid.UUID(done["message_id"])

    async def test_a_stream_can_continue_a_conversation(self, client: AsyncClient) -> None:
        account = await register(client)
        first = await send(client, account["access_token"], "First")

        response = await client.post(
            f"{CHAT}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Second", "conversation_id": first["conversation_id"]},
        )

        start = parse_sse(response.text)[0]
        assert start["conversation_id"] == first["conversation_id"]
        assert start["created"] is False

    async def test_a_mid_stream_failure_is_reported_as_an_event(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        """The status is already 200, so the failure arrives in the stream."""
        account = await register(client)
        groq.error = AITimeoutError()
        groq.error_after_chunks = 2

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        events = parse_sse(response.text)
        assert response.status_code == 200
        assert events[-1]["event"] == "error"
        assert events[-1]["code"] == "ai_timeout"

    async def test_partial_output_is_still_persisted(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)
        groq.error = AITimeoutError()
        groq.error_after_chunks = 2

        response = await client.post(
            f"{CHAT}/stream", headers=bearer(account["access_token"]), json={"message": "Hello"}
        )
        start = parse_sse(response.text)[0]

        detail = await client.get(
            f"{CHAT}/conversations/{start['conversation_id']}",
            headers=bearer(account["access_token"]),
        )
        messages = detail.json()["data"]["messages"]
        assert len(messages) == 2
        assert messages[1]["content"] == "An index "  # the two streamed fragments, verbatim

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.post(f"{CHAT}/stream", json={"message": "Hello"})

        assert response.status_code == 401


class TestProviderErrors:
    """Provider failures map onto the standard error envelope."""

    async def test_a_timeout_becomes_504(self, client: AsyncClient, groq: StubGroqService) -> None:
        account = await register(client)
        groq.error = AITimeoutError()

        response = await client.post(
            CHAT, headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        assert response.status_code == 504
        assert response.json()["meta"]["error"]["code"] == "ai_timeout"

    async def test_a_rate_limit_becomes_429(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)
        groq.error = AIRateLimitError()

        response = await client.post(
            CHAT, headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        assert response.status_code == 429
        assert response.json()["meta"]["error"]["code"] == "ai_rate_limited"

    async def test_an_unconfigured_provider_becomes_503(
        self, client: AsyncClient, groq: StubGroqService
    ) -> None:
        account = await register(client)
        groq.is_available = False

        response = await client.post(
            CHAT, headers=bearer(account["access_token"]), json={"message": "Hello"}
        )

        assert response.status_code == 503
        assert response.json()["meta"]["error"]["code"] == "ai_unavailable"

    async def test_a_failed_turn_leaves_no_orphan_reply(
        self, client: AsyncClient, groq: StubGroqService, session: AsyncSession
    ) -> None:
        """The user's message is kept; no assistant message is invented."""
        account = await register(client)
        groq.error = AITimeoutError()

        await client.post(CHAT, headers=bearer(account["access_token"]), json={"message": "Hi"})

        conversations = await ConversationRepository(session).list(
            filters={"user_id": uuid.UUID(account["user"]["id"])}
        )
        assert len(conversations) == 1
        stored = await MessageRepository(session).list_for_conversation(conversations[0].id)
        assert [message.role.value for message in stored] == ["user"]


class TestHistory:
    """Conversations and transcripts are readable and paginated."""

    async def test_conversations_are_listed(self, client: AsyncClient) -> None:
        account = await register(client)
        await send(client, account["access_token"], "First")
        await send(client, account["access_token"], "Second")

        response = await client.get(
            f"{CHAT}/conversations", headers=bearer(account["access_token"])
        )

        assert response.status_code == 200
        body = assert_envelope(response.json())
        assert body["meta"]["pagination"]["total_items"] == 2
        assert body["data"][0]["message_count"] == 2

    async def test_the_most_recently_active_thread_leads(self, client: AsyncClient) -> None:
        account = await register(client)
        first = await send(client, account["access_token"], "First")
        await send(client, account["access_token"], "Second")
        await send(
            client, account["access_token"], "Again", conversation_id=first["conversation_id"]
        )

        response = await client.get(
            f"{CHAT}/conversations", headers=bearer(account["access_token"])
        )

        assert response.json()["data"][0]["id"] == first["conversation_id"]

    async def test_only_my_conversations_are_listed(self, client: AsyncClient) -> None:
        owner = await register(client)
        await send(client, owner["access_token"], "Mine")
        other = await register(client)

        response = await client.get(f"{CHAT}/conversations", headers=bearer(other["access_token"]))

        assert response.json()["meta"]["pagination"]["total_items"] == 0

    async def test_conversations_paginate(self, client: AsyncClient) -> None:
        account = await register(client)
        for index in range(3):
            await send(client, account["access_token"], f"Message {index}")

        response = await client.get(
            f"{CHAT}/conversations",
            headers=bearer(account["access_token"]),
            params={"page": 2, "page_size": 2},
        )

        body = response.json()
        assert len(body["data"]) == 1
        assert body["meta"]["pagination"]["total_pages"] == 2
        assert body["meta"]["pagination"]["has_previous"] is True

    async def test_conversations_can_be_searched(self, client: AsyncClient) -> None:
        account = await register(client)
        await send(client, account["access_token"], "Explain indexes")
        await send(client, account["access_token"], "Explain vacuum")

        response = await client.get(
            f"{CHAT}/conversations",
            headers=bearer(account["access_token"]),
            params={"q": "vacuum"},
        )

        assert [item["title"] for item in response.json()["data"]] == ["Explain vacuum"]

    async def test_a_transcript_is_returned(self, client: AsyncClient) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "Hello")

        response = await client.get(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert [message["role"] for message in data["messages"]] == ["user", "assistant"]
        assert data["usage"]["total_tokens"] == 54

    async def test_messages_paginate(self, client: AsyncClient) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "First")
        await send(
            client, account["access_token"], "Second", conversation_id=thread["conversation_id"]
        )

        response = await client.get(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
            params={"page": 1, "page_size": 2},
        )

        body = response.json()
        assert len(body["data"]["messages"]) == 2
        assert body["meta"]["pagination"]["total_items"] == 4

    async def test_another_users_transcript_is_not_found(self, client: AsyncClient) -> None:
        owner = await register(client)
        thread = await send(client, owner["access_token"], "Mine")
        intruder = await register(client)

        response = await client.get(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(intruder["access_token"]),
        )

        assert response.status_code == 404

    async def test_statistics_are_reported(self, client: AsyncClient) -> None:
        account = await register(client)
        await send(client, account["access_token"], "Hello")

        response = await client.get(
            f"{CHAT}/conversations/statistics", headers=bearer(account["access_token"])
        )

        data = response.json()["data"]
        assert data["conversations"] == 1
        assert data["messages"] == 2
        assert data["total_tokens"] == 54
        assert data["by_role"] == {"user": 1, "assistant": 1}


class TestRename:
    """Only the owner may retitle a conversation."""

    async def test_a_conversation_is_renamed(self, client: AsyncClient) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "Hello")

        response = await client.patch(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
            json={"title": "  Indexing   notes  "},
        )

        assert response.status_code == 200
        assert response.json()["data"]["title"] == "Indexing notes"

    async def test_a_blank_title_is_rejected(self, client: AsyncClient) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "Hello")

        response = await client.patch(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
            json={"title": "   "},
        )

        assert response.status_code == 422

    async def test_another_users_thread_cannot_be_renamed(self, client: AsyncClient) -> None:
        owner = await register(client)
        thread = await send(client, owner["access_token"], "Mine")
        intruder = await register(client)

        response = await client.patch(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(intruder["access_token"]),
            json={"title": "Hijacked"},
        )

        assert response.status_code == 404


class TestDelete:
    """Deleting a conversation removes its messages too."""

    async def test_a_conversation_is_deleted(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "Hello")

        response = await client.delete(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 200
        assert response.json()["data"]["deleted"] == 1
        assert (
            await MessageRepository(session).count_for_conversation(
                uuid.UUID(thread["conversation_id"])
            )
            == 0
        )

    async def test_deleting_twice_reports_not_found(self, client: AsyncClient) -> None:
        account = await register(client)
        thread = await send(client, account["access_token"], "Hello")
        await client.delete(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        again = await client.delete(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        assert again.status_code == 404

    async def test_another_users_thread_cannot_be_deleted(self, client: AsyncClient) -> None:
        owner = await register(client)
        thread = await send(client, owner["access_token"], "Mine")
        intruder = await register(client)

        response = await client.delete(
            f"{CHAT}/conversations/{thread['conversation_id']}",
            headers=bearer(intruder["access_token"]),
        )

        assert response.status_code == 404

    async def test_all_conversations_are_deleted(self, client: AsyncClient) -> None:
        account = await register(client)
        await send(client, account["access_token"], "First")
        await send(client, account["access_token"], "Second")

        response = await client.delete(
            f"{CHAT}/conversations", headers=bearer(account["access_token"])
        )

        assert response.status_code == 200
        assert response.json()["data"]["deleted"] == 2
        listing = await client.get(f"{CHAT}/conversations", headers=bearer(account["access_token"]))
        assert listing.json()["meta"]["pagination"]["total_items"] == 0

    async def test_deleting_all_spares_other_accounts(self, client: AsyncClient) -> None:
        owner = await register(client)
        await send(client, owner["access_token"], "Mine")
        other = await register(client)
        await send(client, other["access_token"], "Theirs")

        await client.delete(f"{CHAT}/conversations", headers=bearer(other["access_token"]))

        listing = await client.get(f"{CHAT}/conversations", headers=bearer(owner["access_token"]))
        assert listing.json()["meta"]["pagination"]["total_items"] == 1
