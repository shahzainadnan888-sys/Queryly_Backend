"""End-to-end tests for the web-search endpoints.

Both upstreams are stubbed: these assert the module's own behaviour — the
decision, caching, ranking, grounding, persistence and history — without
spending tokens or depending on what the live web happens to say today.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set, since PostgreSQL and Redis are
real:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_search_api.py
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

from app.common.enums import SearchType
from app.core.config import Settings, get_settings
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.dependencies import get_ai_client, get_search_provider
from app.core.exceptions import SearchTimeoutError
from app.core.redis import close_redis, init_redis, redis_manager
from app.repositories.search_history_repository import SearchHistoryRepository
from app.schemas.search import SearchResult
from app.services.groq_service import ChatMessage, CompletionChunk, CompletionResult
from app.services.tavily_service import SearchProviderResponse
from app.utils.tokens import TokenUsage
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the search integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
SEARCH = "/api/v1/search"
ANSWER = "Bitcoin is trading around thirty thousand dollars.\n\nSources:\n• https://news.dev/btc"
MODEL = "llama-3.3-70b-versatile"


class StubGroq:
    """A Groq stand-in that classifies, then answers."""

    def __init__(self) -> None:
        """Answer every classification with 'search', and every turn with ANSWER."""
        self.is_available = True
        self.default_model = MODEL
        self.answer = ANSWER
        self.verdict: dict[str, Any] = {
            "needs_search": True,
            "category": "web",
            "query": "stubbed query",
            "reason": "Stubbed verdict.",
            "confidence": 0.9,
        }
        self.prompts: list[list[ChatMessage]] = []

    def _is_classification(self, messages: Sequence[ChatMessage]) -> bool:
        """Whether this call is the classifier rather than the answer."""
        return bool(messages) and "decide whether" in messages[0].get("content", "").lower()

    async def complete(self, messages: Sequence[ChatMessage], **kwargs: Any) -> CompletionResult:
        """Return the verdict for a classification, else the canned answer."""
        self.prompts.append(list(messages))
        content = json.dumps(self.verdict) if self._is_classification(messages) else self.answer
        return CompletionResult(
            content=content,
            model=kwargs.get("model") or self.default_model,
            usage=TokenUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70),
            finish_reason="stop",
        )

    async def stream(
        self, messages: Sequence[ChatMessage], **kwargs: Any
    ) -> AsyncIterator[CompletionChunk]:
        """Stream the canned answer word by word."""
        self.prompts.append(list(messages))
        model = kwargs.get("model") or self.default_model
        words = self.answer.split(" ")
        for index, word in enumerate(words):
            suffix = "" if index == len(words) - 1 else " "
            yield CompletionChunk(delta=f"{word}{suffix}", model=model)
        yield CompletionChunk(
            done=True,
            model=model,
            usage=TokenUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70),
            finish_reason="stop",
        )


class StubTavily:
    """A search provider stand-in returning fixed results."""

    def __init__(self) -> None:
        """Start available, returning two sources."""
        self.is_available = True
        self.provider = "tavily"
        self.calls: list[tuple[str, SearchType]] = []
        self.error: Exception | None = None
        self.results = [
            SearchResult(
                title="Bitcoin price today and market analysis",
                url="https://news.dev/btc",
                domain="news.dev",
                snippet="Bitcoin trades around thirty thousand.",
                relevance=0.9,
            ),
            SearchResult(
                title="Crypto market roundup for this morning",
                url="https://example.dev/crypto",
                domain="example.dev",
                snippet="Markets moved overnight.",
                relevance=0.7,
            ),
        ]

    async def search(self, query: str, **kwargs: Any) -> SearchProviderResponse:
        """Return the canned results, or raise the configured error."""
        self.calls.append((query, kwargs.get("category", SearchType.WEB)))
        if self.error is not None:
            raise self.error
        return SearchProviderResponse(
            query=query, results=list(self.results), provider="tavily", latency_ms=12.0
        )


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
def groq() -> StubGroq:
    """Return the stub AI provider injected into the application."""
    return StubGroq()


@pytest.fixture
def tavily() -> StubTavily:
    """Return the stub search provider injected into the application."""
    return StubTavily()


@pytest_asyncio.fixture
async def client(
    session: AsyncSession, groq: StubGroq, tavily: StubTavily
) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session and both stubs."""
    from app.main import create_application

    @asynccontextmanager
    async def test_session_scope() -> AsyncIterator[AsyncSession]:
        """Yield the shared test session without closing it."""
        yield session

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_session_factory] = lambda: test_session_scope
    application.dependency_overrides[get_ai_client] = lambda: groq
    application.dependency_overrides[get_search_provider] = lambda: tavily

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the keys a test wrote to Redis."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("auth:revoked", "auth:reset", "search:results", "search:lock"):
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


async def ask(client: AsyncClient, token: str, message: str, **extra: Any) -> dict[str, Any]:
    """Send one search request and return the envelope data."""
    response = await client.post(SEARCH, headers=bearer(token), json={"message": message, **extra})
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


class TestIntentDetection:
    """The assistant decides for itself whether to search."""

    @pytest.mark.parametrize("message", ["Hi", "My name is John", "Thanks!"])
    async def test_conversational_messages_are_not_searched(
        self, client: AsyncClient, tavily: StubTavily, message: str
    ) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], message)

        assert data["decision"]["needs_search"] is False
        assert data["results"] == []
        assert tavily.calls == []

    @pytest.mark.parametrize(
        "message", ["Latest iPhone", "Who won today's football match?", "Current Bitcoin price"]
    )
    async def test_time_sensitive_messages_are_searched(
        self, client: AsyncClient, tavily: StubTavily, message: str
    ) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], message)

        assert data["decision"]["needs_search"] is True
        assert data["decision"]["decided_by"] == "rule"
        assert len(tavily.calls) == 1
        assert data["results"]

    async def test_an_ambiguous_message_goes_to_the_classifier(
        self, client: AsyncClient, groq: StubGroq, tavily: StubTavily
    ) -> None:
        account = await register(client)
        groq.verdict = {
            "needs_search": True,
            "category": "programming",
            "query": "FastAPI latest version",
            "reason": "Versions change.",
            "confidence": 0.8,
        }

        data = await ask(client, account["access_token"], "What is FastAPI?")

        assert data["decision"]["decided_by"] == "model"
        assert data["decision"]["category"] == "programming"
        assert tavily.calls[0][0] == "FastAPI latest version"

    async def test_the_classifier_can_decline_to_search(
        self, client: AsyncClient, groq: StubGroq, tavily: StubTavily
    ) -> None:
        account = await register(client)
        groq.verdict = {
            "needs_search": False,
            "category": "web",
            "query": "x",
            "reason": "Stable concept.",
        }

        data = await ask(client, account["access_token"], "Explain recursion to me")

        assert data["decision"]["needs_search"] is False
        assert tavily.calls == []

    async def test_search_can_be_forced(self, client: AsyncClient, tavily: StubTavily) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], "Hi", force_search=True)

        assert data["decision"]["needs_search"] is True
        assert len(tavily.calls) == 1

    async def test_search_can_be_forbidden(self, client: AsyncClient, tavily: StubTavily) -> None:
        account = await register(client)

        data = await ask(
            client, account["access_token"], "Current Bitcoin price", search_enabled=False
        )

        assert data["decision"]["needs_search"] is False
        assert tavily.calls == []

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.post(SEARCH, json={"message": "Hi"})).status_code == 401

    @pytest.mark.parametrize("message", ["", "   "])
    async def test_an_empty_message_is_rejected(self, client: AsyncClient, message: str) -> None:
        account = await register(client)

        response = await client.post(
            SEARCH, headers=bearer(account["access_token"]), json={"message": message}
        )

        assert response.status_code == 422


class TestGroundedAnswers:
    """Retrieved sources reach the model, and only the answer reaches the client."""

    async def test_sources_are_injected_into_the_prompt(
        self, client: AsyncClient, groq: StubGroq
    ) -> None:
        account = await register(client)

        await ask(client, account["access_token"], "Current Bitcoin price")

        system_prompt = groq.prompts[-1][0]["content"]
        assert "Search results:" in system_prompt
        assert "https://news.dev/btc" in system_prompt
        assert "[1]" in system_prompt

    async def test_the_prompt_forbids_dumping_raw_output(
        self, client: AsyncClient, groq: StubGroq
    ) -> None:
        account = await register(client)

        await ask(client, account["access_token"], "Current Bitcoin price")

        assert "never paste" in groq.prompts[-1][0]["content"].lower()

    async def test_the_answer_is_returned_not_the_raw_results(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], "Current Bitcoin price")

        assert data["answer"] == ANSWER
        assert "Sources:" in data["answer"]

    async def test_results_are_ranked_and_scored(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], "Current Bitcoin price")

        scores = [item["rank_score"] for item in data["results"]]
        assert scores == sorted(scores, reverse=True)
        assert all(0.0 <= score <= 1.0 for score in scores)
        assert data["results"][0]["domain"] == "news.dev"

    async def test_source_fields_are_extracted(self, client: AsyncClient) -> None:
        account = await register(client)

        data = await ask(client, account["access_token"], "Current Bitcoin price")

        source = data["results"][0]
        assert set(source) >= {"title", "url", "domain", "snippet", "published_at"}

    async def test_no_search_means_no_search_block(
        self, client: AsyncClient, groq: StubGroq
    ) -> None:
        """An unsearched turn produces exactly the prompt chat would have used."""
        account = await register(client)

        await ask(client, account["access_token"], "Hi")

        assert "Search results:" not in groq.prompts[-1][0]["content"]

    async def test_the_exchange_is_persisted_like_a_chat_turn(self, client: AsyncClient) -> None:
        account = await register(client)
        data = await ask(client, account["access_token"], "Current Bitcoin price")

        detail = await client.get(
            f"/api/v1/chat/conversations/{data['conversation_id']}",
            headers=bearer(account["access_token"]),
        )

        messages = detail.json()["data"]["messages"]
        assert [message["role"] for message in messages] == ["user", "assistant"]
        assert messages[1]["content"] == ANSWER

    async def test_a_conversation_can_be_continued(self, client: AsyncClient) -> None:
        account = await register(client)
        first = await ask(client, account["access_token"], "Current Bitcoin price")

        second = await ask(
            client,
            account["access_token"],
            "And Ethereum?",
            conversation_id=first["conversation_id"],
        )

        assert second["conversation_id"] == first["conversation_id"]
        assert second["created"] is False


class TestCaching:
    """Identical searches are served from Redis."""

    async def test_a_repeat_search_hits_the_cache(
        self, client: AsyncClient, tavily: StubTavily
    ) -> None:
        account = await register(client)

        first = await ask(client, account["access_token"], "Current Bitcoin price")
        second = await ask(client, account["access_token"], "current bitcoin PRICE")

        assert first["cached"] is False
        assert second["cached"] is True
        assert len(tavily.calls) == 1

    async def test_cached_results_match_the_originals(self, client: AsyncClient) -> None:
        account = await register(client)
        first = await ask(client, account["access_token"], "Current Bitcoin price")

        second = await ask(client, account["access_token"], "Current Bitcoin price")

        assert [item["url"] for item in second["results"]] == [
            item["url"] for item in first["results"]
        ]

    async def test_a_different_query_misses_the_cache(
        self, client: AsyncClient, tavily: StubTavily
    ) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Current Bitcoin price")

        await ask(client, account["access_token"], "Latest iPhone news")

        assert len(tavily.calls) == 2

    async def test_the_cache_is_shared_between_users(
        self, client: AsyncClient, tavily: StubTavily
    ) -> None:
        """The web is public: two users asking the same thing cost one search."""
        first = await register(client)
        second = await register(client)
        await ask(client, first["access_token"], "Current Bitcoin price")

        data = await ask(client, second["access_token"], "Current Bitcoin price")

        assert data["cached"] is True
        assert len(tavily.calls) == 1


class TestProviderFailures:
    """A search failure degrades the answer instead of failing the request."""

    async def test_a_timeout_still_answers(self, client: AsyncClient, tavily: StubTavily) -> None:
        account = await register(client)
        tavily.error = SearchTimeoutError()

        data = await ask(client, account["access_token"], "Current Bitcoin price")

        assert data["decision"]["needs_search"] is True
        assert data["results"] == []
        assert data["answer"] == ANSWER

    async def test_an_unconfigured_provider_still_answers(
        self, client: AsyncClient, tavily: StubTavily
    ) -> None:
        account = await register(client)
        tavily.is_available = False

        data = await ask(client, account["access_token"], "Current Bitcoin price")

        assert data["results"] == []
        assert data["answer"] == ANSWER

    async def test_a_failed_search_is_not_recorded_as_successful(
        self, client: AsyncClient, tavily: StubTavily, session: AsyncSession
    ) -> None:
        account = await register(client)
        tavily.error = SearchTimeoutError()

        await ask(client, account["access_token"], "Current Bitcoin price")

        entries = await SearchHistoryRepository(session).list(
            filters={"user_id": uuid.UUID(account["user"]["id"])}
        )
        assert len(entries) == 1
        assert entries[0].result_count == 0


class TestStreaming:
    """The stream announces the decision and sources before the answer."""

    async def test_the_event_sequence(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Current Bitcoin price"},
        )

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(response.text)
        assert events[0]["event"] == "decision"
        assert events[1]["event"] == "sources"
        assert events[2]["event"] == "start"
        assert events[-1]["event"] == "done"

    async def test_the_sources_event_carries_ranked_results(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Current Bitcoin price"},
        )

        sources = parse_sse(response.text)[1]
        assert sources["provider"] == "tavily"
        assert sources["results"][0]["url"] == "https://news.dev/btc"

    async def test_an_unsearched_turn_emits_no_sources(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream", headers=bearer(account["access_token"]), json={"message": "Hi"}
        )

        events = parse_sse(response.text)
        assert events[0]["event"] == "decision"
        assert events[0]["decision"]["needs_search"] is False
        assert not [event for event in events if event["event"] == "sources"]

    async def test_the_deltas_reassemble_into_the_answer(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Current Bitcoin price"},
        )

        deltas = [e["content"] for e in parse_sse(response.text) if e["event"] == "delta"]
        assert "".join(deltas) == ANSWER

    async def test_the_stream_closes_with_the_sentinel(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Current Bitcoin price"},
        )

        assert response.text.rstrip().endswith("data: [DONE]")

    async def test_the_streamed_answer_is_persisted(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{SEARCH}/stream",
            headers=bearer(account["access_token"]),
            json={"message": "Current Bitcoin price"},
        )
        done = parse_sse(response.text)[-1]

        detail = await client.get(
            f"/api/v1/chat/conversations/{done['conversation_id']}",
            headers=bearer(account["access_token"]),
        )
        assert detail.json()["data"]["messages"][1]["content"] == ANSWER

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.post(f"{SEARCH}/stream", json={"message": "Hi"})

        assert response.status_code == 401


class TestHistory:
    """Only searches that reached a provider are recorded."""

    async def test_a_search_is_recorded(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Current Bitcoin price")

        response = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        body = assert_envelope(response.json())
        assert body["meta"]["pagination"]["total_items"] == 1
        entry = body["data"][0]
        assert entry["provider"] == "tavily"
        assert entry["result_count"] == 2
        assert entry["duration_ms"] >= 0
        assert entry["cached"] is False
        assert entry["conversation_id"]

    async def test_an_unsearched_turn_is_not_recorded(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Hi")

        response = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        assert response.json()["meta"]["pagination"]["total_items"] == 0

    async def test_a_cache_hit_is_recorded_as_cached(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Current Bitcoin price")
        await ask(client, account["access_token"], "Current Bitcoin price")

        response = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        entries = response.json()["data"]
        assert len(entries) == 2
        assert {entry["cached"] for entry in entries} == {True, False}

    async def test_history_is_private(self, client: AsyncClient) -> None:
        owner = await register(client)
        await ask(client, owner["access_token"], "Current Bitcoin price")
        other = await register(client)

        response = await client.get(f"{SEARCH}/history", headers=bearer(other["access_token"]))

        assert response.json()["meta"]["pagination"]["total_items"] == 0

    async def test_history_paginates(self, client: AsyncClient) -> None:
        account = await register(client)
        for index in range(3):
            await ask(client, account["access_token"], f"Latest news about topic {index}")

        response = await client.get(
            f"{SEARCH}/history",
            headers=bearer(account["access_token"]),
            params={"page": 2, "page_size": 2},
        )

        body = response.json()
        assert len(body["data"]) == 1
        assert body["meta"]["pagination"]["total_pages"] == 2

    async def test_history_can_be_searched(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Latest iPhone news")
        await ask(client, account["access_token"], "Current Bitcoin price")

        response = await client.get(
            f"{SEARCH}/history",
            headers=bearer(account["access_token"]),
            params={"q": "iphone"},
        )

        assert len(response.json()["data"]) == 1

    async def test_statistics_are_reported(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Current Bitcoin price")

        response = await client.get(
            f"{SEARCH}/history/statistics", headers=bearer(account["access_token"])
        )

        data = response.json()["data"]
        assert data["total"] == 1
        assert data["cached"] == 0
        assert sum(data["by_type"].values()) == 1

    async def test_history_can_be_cleared(self, client: AsyncClient) -> None:
        account = await register(client)
        await ask(client, account["access_token"], "Current Bitcoin price")

        deleted = await client.delete(f"{SEARCH}/history", headers=bearer(account["access_token"]))
        remaining = await client.get(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        assert deleted.json()["data"]["deleted"] == 1
        assert remaining.json()["meta"]["pagination"]["total_items"] == 0

    async def test_clearing_spares_other_accounts(self, client: AsyncClient) -> None:
        owner = await register(client)
        await ask(client, owner["access_token"], "Current Bitcoin price")
        other = await register(client)

        await client.delete(f"{SEARCH}/history", headers=bearer(other["access_token"]))

        listing = await client.get(f"{SEARCH}/history", headers=bearer(owner["access_token"]))
        assert listing.json()["meta"]["pagination"]["total_items"] == 1

    async def test_clearing_history_keeps_the_conversation(self, client: AsyncClient) -> None:
        account = await register(client)
        data = await ask(client, account["access_token"], "Current Bitcoin price")

        await client.delete(f"{SEARCH}/history", headers=bearer(account["access_token"]))

        detail = await client.get(
            f"/api/v1/chat/conversations/{data['conversation_id']}",
            headers=bearer(account["access_token"]),
        )
        assert detail.status_code == 200
        assert len(detail.json()["data"]["messages"]) == 2

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.get(f"{SEARCH}/history")).status_code == 401
        assert (await client.delete(f"{SEARCH}/history")).status_code == 401
