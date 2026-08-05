"""Ranking and de-duplicating search results.

The provider's own relevance score is only one signal. A page that matches the
query but is three years out of date is a poor source for "latest iPhone", and a
content farm restating someone else's article is a poor source for anything. The
final ordering blends three signals — relevance, freshness and authority — and
drops duplicates before they reach the prompt.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from app.common.enums import SearchType
from app.core.config import Settings
from app.core.constants import (
    AUTHORITATIVE_DOMAIN_SUFFIXES,
    AUTHORITATIVE_DOMAINS,
    LOW_AUTHORITY_DOMAINS,
    RANK_WEIGHT_AUTHORITY,
    RANK_WEIGHT_FRESHNESS,
    RANK_WEIGHT_RELEVANCE,
)
from app.core.logging import get_logger
from app.schemas.search import SearchResult
from app.services.base import BaseService
from app.utils.datetime_utils import utc_now

log = get_logger(__name__)

#: Freshness half-life per category, in days. A result loses half its freshness
#: score every half-life, so news decays in a day and reference material barely
#: decays at all.
_HALF_LIFE_DAYS: Final[dict[SearchType, float]] = {
    SearchType.NEWS: 1.0,
    SearchType.SPORTS: 1.0,
    SearchType.FINANCE: 2.0,
    SearchType.PRODUCT: 30.0,
    SearchType.COMPANY: 60.0,
    SearchType.TECHNOLOGY: 120.0,
    SearchType.PROGRAMMING: 240.0,
    SearchType.MEDICAL: 365.0,
    SearchType.SCIENCE: 365.0,
    SearchType.EDUCATION: 365.0,
    SearchType.TRAVEL: 120.0,
    SearchType.WEB: 180.0,
}

#: Given to results the provider dates as unknown: neither fresh nor stale.
_UNDATED_FRESHNESS: Final[float] = 0.5

_TITLE_NOISE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9 ]+")
#: Titles sharing this proportion of their words are treated as the same story.
_TITLE_OVERLAP_THRESHOLD: Final[float] = 0.85
#: Titles shorter than this are compared by URL only. Two short titles can share
#: every significant word and still be different pages — "Python 3.13" and
#: "Python 3.14" both reduce to {"python"} — so the similarity test is reserved
#: for titles long enough for the overlap to mean something.
_MIN_TITLE_WORDS_FOR_SIMILARITY: Final[int] = 4


class SearchRankingService(BaseService):
    """Scores, orders and de-duplicates provider results."""

    def __init__(self, *, config: Settings | None = None) -> None:
        """Bind the service to the configured thresholds."""
        super().__init__(config=config)

    def rank(
        self,
        results: Sequence[SearchResult],
        *,
        category: SearchType = SearchType.WEB,
        limit: int | None = None,
    ) -> list[SearchResult]:
        """Return the best results, scored and ordered.

        Args:
            results: Normalised provider results.
            category: Topic of the search, which sets how fast freshness decays.
            limit: Maximum number of results to keep.

        Returns:
            Ranked results, best first, without duplicates.
        """
        if not results:
            return []

        deduped = self.deduplicate(results)
        scored = [self._score(result, category=category) for result in deduped]
        kept = [result for result in scored if result.relevance >= self.settings.SEARCH_MIN_SCORE]

        # Everything scoring below the floor means a weak query rather than a
        # failed one; keep the best of a bad set instead of returning nothing.
        if not kept:
            kept = scored

        kept.sort(key=lambda result: result.rank_score, reverse=True)
        top = kept[: limit or self.settings.SEARCH_MAX_RESULTS]

        log.debug(
            "Ranked {} result(s) down to {} (category={})", len(results), len(top), category.value
        )
        return top

    def deduplicate(self, results: Sequence[SearchResult]) -> list[SearchResult]:
        """Drop results that repeat a URL, or restate a title already kept.

        The first occurrence wins, so provider order decides between two copies
        of the same story.

        Args:
            results: Results to filter.

        Returns:
            The surviving results, in their original order.
        """
        seen_urls: set[str] = set()
        seen_titles: list[set[str]] = []
        unique: list[SearchResult] = []

        for result in results:
            key = _canonical_url(result.url)
            if key in seen_urls:
                continue

            words = _title_words(result.title)
            comparable = len(words) >= _MIN_TITLE_WORDS_FOR_SIMILARITY
            if comparable and any(
                _overlap(words, kept) >= _TITLE_OVERLAP_THRESHOLD for kept in seen_titles
            ):
                continue

            seen_urls.add(key)
            if comparable:
                seen_titles.append(words)
            unique.append(result)

        return unique

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def _score(self, result: SearchResult, *, category: SearchType) -> SearchResult:
        """Return a copy of ``result`` with its three signals and blend filled in."""
        freshness = self.freshness(result, category=category)
        authority = self.authority(result.domain)
        blended = (
            RANK_WEIGHT_RELEVANCE * result.relevance
            + RANK_WEIGHT_FRESHNESS * freshness
            + RANK_WEIGHT_AUTHORITY * authority
        )
        return result.model_copy(
            update={
                "freshness": round(freshness, 4),
                "authority": round(authority, 4),
                "rank_score": round(min(1.0, max(0.0, blended)), 4),
            }
        )

    def freshness(self, result: SearchResult, *, category: SearchType) -> float:
        """Score how recent a result is, from 0 (stale) to 1 (just published).

        The score halves every category-specific half-life, so a day-old article
        is stale news but a perfectly current programming reference.

        Args:
            result: The result to score.
            category: Topic of the search.

        Returns:
            The freshness score.
        """
        if result.published_at is None:
            return _UNDATED_FRESHNESS

        age_days = max(0.0, (utc_now() - result.published_at).total_seconds() / 86_400)
        half_life = _HALF_LIFE_DAYS.get(category, _HALF_LIFE_DAYS[SearchType.WEB])
        return float(0.5 ** (age_days / half_life))

    @staticmethod
    def authority(domain: str) -> float:
        """Score how much weight a domain's word should carry.

        Args:
            domain: Host the result was published on.

        Returns:
            A score from 0 (aggregator) to 1 (institutional source).
        """
        host = domain.lower().removeprefix("www.")
        if not host:
            return 0.3

        if host in LOW_AUTHORITY_DOMAINS or any(
            host.endswith(f".{low}") for low in LOW_AUTHORITY_DOMAINS
        ):
            return 0.2
        if host.endswith(AUTHORITATIVE_DOMAIN_SUFFIXES):
            return 1.0
        if host in AUTHORITATIVE_DOMAINS or any(
            host.endswith(f".{known}") for known in AUTHORITATIVE_DOMAINS
        ):
            return 0.9
        return 0.5


def _canonical_url(url: str) -> str:
    """Return a comparable form of a URL, ignoring scheme, ``www.`` and slashes."""
    stripped = url.strip().lower()
    for prefix in ("https://", "http://"):
        stripped = stripped.removeprefix(prefix)
    return stripped.removeprefix("www.").rstrip("/")


def _title_words(title: str) -> set[str]:
    """Return the significant words of a title, lower-cased and de-punctuated."""
    cleaned = _TITLE_NOISE.sub(" ", title.lower())
    return {word for word in cleaned.split() if len(word) > 2}


def _overlap(left: set[str], right: set[str]) -> float:
    """Return how much two word sets share, from 0 to 1."""
    if not left or not right:
        return 0.0
    return len(left & right) / min(len(left), len(right))


__all__ = ["SearchRankingService"]
