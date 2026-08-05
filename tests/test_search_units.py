"""Unit tests for the search decision engine, ranking and the provider client."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.common.enums import SearchType
from app.core.config import get_settings
from app.core.exceptions import (
    AITimeoutError,
    SearchProviderError,
    SearchRateLimitError,
    SearchTimeoutError,
)
from app.schemas.search import SearchResult
from app.services.groq_service import CompletionResult
from app.services.prompts import PromptContext, SystemPromptBuilder, WebSearchSection
from app.services.search_decision_service import SearchDecisionService
from app.services.search_ranking_service import SearchRankingService
from app.services.tavily_service import TavilyService
from app.utils.tokens import TokenUsage


class StubGroq:
    """A Groq stand-in that returns a fixed classifier verdict."""

    def __init__(self, verdict: dict[str, Any] | str | None = None) -> None:
        """Start available, answering with ``verdict``."""
        self.is_available = True
        self.default_model = "stub-model"
        self.verdict = verdict
        self.error: Exception | None = None
        self.calls: list[list[dict[str, str]]] = []

    async def complete(self, messages: Any, **kwargs: Any) -> CompletionResult:
        """Return the canned verdict, or raise the configured error."""
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        content = self.verdict if isinstance(self.verdict, str) else json.dumps(self.verdict)
        return CompletionResult(
            content=content, model="stub-model", usage=TokenUsage(), finish_reason="stop"
        )


def decision_service(verdict: dict[str, Any] | str | None = None) -> SearchDecisionService:
    """Build the decision service over a stubbed classifier."""
    return SearchDecisionService(groq=StubGroq(verdict))  # type: ignore[arg-type]


def result(
    *,
    url: str = "https://example.dev/a",
    title: str = "A title about indexes",
    relevance: float = 0.8,
    domain: str | None = None,
    published_at: datetime | None = None,
) -> SearchResult:
    """Build a search result for the ranking tests."""
    return SearchResult(
        title=title,
        url=url,
        domain=domain if domain is not None else url.split("/")[2],
        snippet="snippet",
        relevance=relevance,
        published_at=published_at,
    )


class TestDecisionRules:
    """The obvious cases are settled without calling a model."""

    @pytest.mark.parametrize(
        "message",
        ["Hi", "hello", "Thanks!", "good morning", "ok", "bye", "How are you?"],
    )
    async def test_small_talk_is_not_searched(self, message: str) -> None:
        decision = await decision_service().decide(message)

        assert decision.needs_search is False
        assert decision.decided_by == "rule"

    @pytest.mark.parametrize(
        "message",
        ["My name is John", "I'm a backend developer", "call me Sam", "What is my name?"],
    )
    async def test_personal_statements_are_not_searched(self, message: str) -> None:
        decision = await decision_service().decide(message)

        assert decision.needs_search is False
        assert decision.decided_by == "rule"

    @pytest.mark.parametrize(
        "message",
        [
            "Translate this to French: hello",
            "Summarise this paragraph for me",
            "Write me a poem about rain",
            "Fix this function for me",
        ],
    )
    async def test_self_contained_requests_are_not_searched(self, message: str) -> None:
        decision = await decision_service().decide(message)

        assert decision.needs_search is False

    @pytest.mark.parametrize(
        "message",
        [
            "Latest iPhone",
            "Who won today's football match?",
            "Current Bitcoin price",
            "What is the news right now?",
            "weather forecast",
            "What happened in 2026?",
        ],
    )
    async def test_time_sensitive_questions_are_searched(self, message: str) -> None:
        decision = await decision_service().decide(message)

        assert decision.needs_search is True
        assert decision.decided_by == "rule"

    async def test_an_empty_message_is_not_searched(self) -> None:
        assert (await decision_service().decide("   ")).needs_search is False

    async def test_a_very_long_message_is_not_searched(self) -> None:
        decision = await decision_service().decide("word " * 800)

        assert decision.needs_search is False
        assert decision.decided_by == "rule"


class TestDecisionClassifier:
    """Ambiguous messages go to the model."""

    async def test_the_verdict_is_honoured(self) -> None:
        service = decision_service(
            {
                "needs_search": True,
                "category": "programming",
                "query": "FastAPI latest release",
                "reason": "Version changes often.",
                "confidence": 0.8,
            }
        )

        decision = await service.decide("What is FastAPI?")

        assert decision.needs_search is True
        assert decision.category is SearchType.PROGRAMMING
        assert decision.query == "FastAPI latest release"
        assert decision.decided_by == "model"

    async def test_a_negative_verdict_is_honoured(self) -> None:
        service = decision_service(
            {"needs_search": False, "category": "web", "query": "x", "reason": "Stable concept."}
        )

        assert (await service.decide("Explain recursion")).needs_search is False

    async def test_json_wrapped_in_prose_is_still_read(self) -> None:
        service = decision_service(
            'Sure! ```json\n{"needs_search": true, "category": "news", "query": "q", '
            '"reason": "r", "confidence": 0.7}\n``` hope that helps'
        )

        decision = await service.decide("Explain something ambiguous")

        assert decision.needs_search is True
        assert decision.category is SearchType.NEWS

    async def test_an_unreadable_verdict_falls_back_to_no_search(self) -> None:
        service = decision_service("I think you should search for that")

        decision = await service.decide("Explain something ambiguous")

        assert decision.needs_search is False
        assert "unreadable" in decision.reason.lower()

    async def test_an_invalid_category_is_inferred_instead(self) -> None:
        service = decision_service(
            {
                "needs_search": True,
                "category": "astrology",
                "query": "python asyncio",
                "reason": "r",
            }
        )

        decision = await service.decide("Something about python asyncio internals")

        assert decision.category is SearchType.PROGRAMMING

    async def test_a_classifier_failure_does_not_fail_the_turn(self) -> None:
        """A search that cannot be decided degrades to answering directly."""
        service = SearchDecisionService(groq=StubGroq())  # type: ignore[arg-type]
        service.groq.error = AITimeoutError()  # type: ignore[attr-defined]

        decision = await service.decide("Explain something ambiguous")

        assert decision.needs_search is False
        assert decision.decided_by == "rule"

    async def test_no_classifier_means_no_search(self) -> None:
        service = SearchDecisionService(groq=StubGroq())  # type: ignore[arg-type]
        service.groq.is_available = False  # type: ignore[attr-defined]

        assert (await service.decide("Ambiguous question here")).needs_search is False


class TestDecisionOverrides:
    """The caller can force the outcome either way."""

    async def test_force_search_skips_the_decision(self) -> None:
        decision = await decision_service().decide("Hi", force_search=True)

        assert decision.needs_search is True
        assert decision.decided_by == "override"

    async def test_disabling_search_wins_over_force(self) -> None:
        decision = await decision_service().decide(
            "Latest iPhone", force_search=True, search_enabled=False
        )

        assert decision.needs_search is False
        assert decision.decided_by == "override"

    async def test_an_explicit_category_is_kept(self) -> None:
        decision = await decision_service().decide("Latest iPhone", category=SearchType.MEDICAL)

        assert decision.category is SearchType.MEDICAL


class TestCategoryInference:
    """Queries are routed to a topical category."""

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            ("How do I use asyncio in python?", SearchType.PROGRAMMING),
            ("current bitcoin price", SearchType.FINANCE),
            ("who won the football match", SearchType.SPORTS),
            ("symptoms of the flu", SearchType.MEDICAL),
            ("cheap flights to Karachi", SearchType.TRAVEL),
            ("latest iphone specs", SearchType.PRODUCT),
            ("something entirely unclassifiable", SearchType.WEB),
        ],
    )
    def test_inference(self, message: str, expected: SearchType) -> None:
        assert decision_service().infer_category(message) is expected


class TestRanking:
    """Results are ordered by relevance, freshness and authority."""

    def test_relevance_dominates_between_equals(self) -> None:
        service = SearchRankingService()
        ranked = service.rank(
            [
                result(url="https://a.dev/1", relevance=0.4, title="First result"),
                result(url="https://b.dev/2", relevance=0.9, title="Second result"),
            ]
        )

        assert ranked[0].url == "https://b.dev/2"

    def test_authority_breaks_a_tie(self) -> None:
        service = SearchRankingService()
        ranked = service.rank(
            [
                result(url="https://random-blog.dev/x", relevance=0.8, title="Blog post"),
                result(url="https://en.wikipedia.org/y", relevance=0.8, title="Encyclopaedia"),
            ]
        )

        assert ranked[0].domain == "en.wikipedia.org"
        assert ranked[0].authority > ranked[1].authority

    def test_freshness_decays_faster_for_news(self) -> None:
        service = SearchRankingService()
        week_old = result(published_at=datetime.now(UTC) - timedelta(days=7))

        as_news = service.freshness(week_old, category=SearchType.NEWS)
        as_reference = service.freshness(week_old, category=SearchType.PROGRAMMING)

        assert as_news < 0.1
        assert as_reference > 0.9

    def test_an_undated_result_is_neither_fresh_nor_stale(self) -> None:
        assert SearchRankingService().freshness(result(), category=SearchType.NEWS) == 0.5

    def test_duplicate_urls_are_dropped(self) -> None:
        service = SearchRankingService()
        results = [
            result(url="https://example.dev/a", title="One"),
            result(url="http://www.example.dev/a/", title="Two"),
        ]

        assert len(service.deduplicate(results)) == 1

    def test_restated_titles_are_dropped(self) -> None:
        service = SearchRankingService()
        results = [
            result(url="https://a.dev/1", title="Bitcoin price rises above thirty thousand"),
            result(url="https://b.dev/2", title="Bitcoin price rises above thirty thousand"),
        ]

        assert len(service.deduplicate(results)) == 1

    def test_distinct_stories_are_kept(self) -> None:
        service = SearchRankingService()
        results = [
            result(url="https://a.dev/1", title="Bitcoin price rises sharply"),
            result(url="https://b.dev/2", title="Ethereum network upgrade ships"),
        ]

        assert len(service.deduplicate(results)) == 2

    def test_the_limit_is_honoured(self) -> None:
        service = SearchRankingService()
        results = [
            result(url=f"https://d{i}.dev/{i}", title=f"Title number {i}") for i in range(10)
        ]

        assert len(service.rank(results, limit=3)) == 3

    def test_weak_results_are_kept_when_nothing_is_strong(self) -> None:
        """A weak query should degrade the answer, not empty it."""
        service = SearchRankingService()
        results = [result(url="https://a.dev/1", relevance=0.01, title="Barely relevant")]

        assert len(service.rank(results)) == 1

    def test_scores_stay_within_range(self) -> None:
        service = SearchRankingService()
        ranked = service.rank(
            [result(relevance=1.0, domain="nih.gov", published_at=datetime.now(UTC))]
        )

        assert 0.0 <= ranked[0].rank_score <= 1.0

    def test_ranking_nothing_yields_nothing(self) -> None:
        assert SearchRankingService().rank([]) == []

    @pytest.mark.parametrize(
        ("domain", "floor", "ceiling"),
        [
            ("nih.gov", 0.95, 1.0),
            ("en.wikipedia.org", 0.85, 0.95),
            ("some-random-site.dev", 0.4, 0.6),
            ("pinterest.com", 0.0, 0.25),
        ],
    )
    def test_authority_scoring(self, domain: str, floor: float, ceiling: float) -> None:
        score = SearchRankingService.authority(domain)

        assert floor <= score <= ceiling


class TestWebSearchPromptSection:
    """Retrieved sources reach the model as instructions, not raw output."""

    def test_it_renders_nothing_without_results(self) -> None:
        assert WebSearchSection().render(PromptContext()) is None

    def test_it_lists_numbered_sources(self) -> None:
        rendered = WebSearchSection().render(
            PromptContext(
                search_results=[
                    {"title": "Indexes", "url": "https://example.dev/i", "snippet": "About indexes"}
                ]
            )
        )

        assert "[1] Indexes" in rendered
        assert "https://example.dev/i" in rendered
        assert "Sources:" in rendered

    def test_it_forbids_dumping_raw_results(self) -> None:
        rendered = WebSearchSection().render(
            PromptContext(search_results=[{"title": "T", "url": "https://e.dev"}])
        )

        assert "never paste" in rendered.lower()

    def test_the_builder_includes_it_by_default(self) -> None:
        assert "web_search" in {section.name for section in SystemPromptBuilder().sections}

    def test_a_plain_chat_prompt_is_unchanged_by_it(self) -> None:
        """Registering the section must not alter an ordinary chat turn."""
        builder = SystemPromptBuilder()

        prompt = builder.build(PromptContext())

        assert "Search results:" not in prompt


class TestTavilyClient:
    """The provider's response is normalised and its failures translated."""

    def _service(self, handler: Any) -> TavilyService:
        """Build a service whose HTTP calls are answered by ``handler``."""
        config = get_settings().model_copy(update={"SEARCH_API_KEY": "tvly-test"})
        service = TavilyService.__new__(TavilyService)
        service.settings = config
        service._initialised = True
        service._client = httpx.AsyncClient(
            base_url="https://api.tavily.test", transport=httpx.MockTransport(handler)
        )
        return service

    async def test_results_are_normalised(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "query": "indexes",
                    "answer": "An index speeds up reads.",
                    "results": [
                        {
                            "title": "Indexes explained",
                            "url": "https://www.example.dev/indexes?utm=1",
                            "content": "An index is a lookup structure.",
                            "score": 0.91,
                        }
                    ],
                },
            )

        response = await self._service(handler).search("indexes")

        assert response.provider == "tavily"
        assert response.answer == "An index speeds up reads."
        assert len(response.results) == 1
        assert response.results[0].domain == "example.dev"
        assert response.results[0].relevance == pytest.approx(0.91)

    async def test_publication_dates_are_parsed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Story",
                            "url": "https://news.dev/1",
                            "content": "c",
                            "score": 0.5,
                            "published_date": "Tue, 28 Jul 2026 13:00:00 GMT",
                        }
                    ]
                },
            )

        response = await self._service(handler).search("news", category=SearchType.NEWS)

        published = response.results[0].published_at
        assert published is not None
        assert published.year == 2026 and published.tzinfo is not None

    async def test_an_unparsable_date_is_treated_as_absent(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "S",
                            "url": "https://n.dev/1",
                            "score": 0.5,
                            "published_date": "?",
                        }
                    ]
                },
            )

        response = await self._service(handler).search("news")

        assert response.results[0].published_at is None

    async def test_results_without_a_url_are_dropped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"results": [{"title": "No link", "score": 0.9}]})

        assert (await self._service(handler).search("q")).results == []

    async def test_news_queries_request_the_news_topic(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"results": []})

        await self._service(handler).search("headlines", category=SearchType.NEWS)

        assert seen["topic"] == "news"
        assert "days" in seen

    async def test_deep_categories_use_the_advanced_crawl(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen.update(json.loads(request.content))
            return httpx.Response(200, json={"results": []})

        await self._service(handler).search("dosage", category=SearchType.MEDICAL)

        assert seen["search_depth"] == "advanced"

    async def test_a_rate_limit_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"detail": "slow down"}, headers={"retry-after": "30"})

        with pytest.raises(SearchRateLimitError) as exc_info:
            await self._service(handler).search("q")

        assert exc_info.value.headers == {"Retry-After": "30"}

    async def test_a_timeout_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow", request=request)

        with pytest.raises(SearchTimeoutError):
            await self._service(handler).search("q")

    @pytest.mark.parametrize("status_code", [400, 401, 403, 500])
    async def test_error_statuses_are_translated(self, status_code: int) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status_code, json={"detail": {"error": "nope"}})

        with pytest.raises(SearchProviderError):
            await self._service(handler).search("q")

    async def test_a_malformed_body_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"not json")

        with pytest.raises(SearchProviderError):
            await self._service(handler).search("q")

    async def test_snippets_are_truncated_to_the_configured_length(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"results": [{"title": "T", "url": "https://e.dev", "content": "x" * 5000}]},
            )

        service = self._service(handler)
        response = await service.search("q")

        assert len(response.results[0].snippet) == service.settings.SEARCH_SNIPPET_MAX_CHARS
