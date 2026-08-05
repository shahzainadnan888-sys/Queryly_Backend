"""Deciding whether a message needs the live web.

Searching every message would be slow, expensive and often wrong: "Hi" and "My
name is John" have nothing to look up. The decision runs in two stages.

**Rules first.** Greetings, small talk and statements about the user are settled
without a model call, as are the unmistakable cases in the other direction —
"latest", "today's", "current price". This keeps the common paths free and
instant.

**The classifier second.** Anything a rule cannot settle goes to a small, fast
model that answers with a strict JSON verdict, a topical category and a refined
query. If that call fails the message is answered directly rather than blocking
on the classifier — a missing search degrades the answer, a failed request
denies it entirely.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

from app.common.enums import SearchType
from app.core.config import Settings
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger
from app.schemas.search import SearchDecision
from app.services.base import BaseService
from app.services.groq_service import GroqService

log = get_logger(__name__)

#: Longest message the classifier is asked about; longer ones are searched on
#: their rules alone, since a wall of text is rarely a lookup.
_MAX_CLASSIFIABLE_CHARS: Final[int] = 2_000

#: Messages that are pure social opening or closing.
_SMALL_TALK: Final[frozenset[str]] = frozenset(
    {
        "hi",
        "hii",
        "hey",
        "hello",
        "yo",
        "hiya",
        "good morning",
        "good afternoon",
        "good evening",
        "good night",
        "how are you",
        "how are you?",
        "how's it going",
        "what's up",
        "sup",
        "thanks",
        "thank you",
        "thanks!",
        "ty",
        "ok",
        "okay",
        "cool",
        "nice",
        "great",
        "bye",
        "goodbye",
        "see you",
        "yes",
        "no",
        "sure",
        "please",
        "sorry",
    }
)

#: Statements about the user, or requests aimed at the assistant itself.
_PERSONAL_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^\s*(my name is|i am|i'm|call me)\b", re.IGNORECASE),
    re.compile(r"^\s*(remember|note) that\b", re.IGNORECASE),
    re.compile(r"\bwhat('| i)s my name\b", re.IGNORECASE),
    re.compile(r"^\s*(who are you|what are you|what can you do)\b", re.IGNORECASE),
)

#: Requests to transform text the user already supplied.
_SELF_CONTAINED_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^\s*(translate|rephrase|summari[sz]e|proofread|rewrite)\b", re.IGNORECASE),
    re.compile(r"^\s*(write|draft|compose) (me )?(a|an|some)\b", re.IGNORECASE),
    re.compile(r"^\s*(fix|debug|refactor|explain) (this|my|the following)\b", re.IGNORECASE),
)

#: Wording that only makes sense against current information.
_TIME_SENSITIVE: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"\b(latest|newest|current|today'?s?|tonight|yesterday|this (week|month|year))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(right now|at the moment|so far|up to date|recently|just (released|announced))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(news|headlines|score|scores|weather|forecast)\b", re.IGNORECASE),
    re.compile(r"\b(price|stock|shares|exchange rate|market cap)\b", re.IGNORECASE),
    re.compile(r"\bwho won\b|\bwho is winning\b", re.IGNORECASE),
    re.compile(r"\b(in|since|for) 20\d\d\b", re.IGNORECASE),
)

#: Category hints, checked in order; the first match wins.
_CATEGORY_PATTERNS: Final[tuple[tuple[SearchType, re.Pattern[str]], ...]] = (
    (
        SearchType.PROGRAMMING,
        re.compile(
            r"\b(python|javascript|typescript|rust|golang|java|sql|api|sdk|library|framework|"
            r"fastapi|django|react|docker|kubernetes|git|regex|compiler|stack ?trace|npm|pip)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.FINANCE,
        re.compile(
            r"\b(price|stock|shares|crypto|bitcoin|ethereum|nasdaq|inflation|interest rate|"
            r"exchange rate|earnings|market cap|ipo)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.SPORTS,
        re.compile(
            r"\b(match|football|soccer|cricket|tennis|nba|nfl|fifa|league|tournament|"
            r"score|fixture|world cup|olympics)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.MEDICAL,
        re.compile(
            r"\b(symptoms?|diagnos[ie]s|treatments?|medications?|dosages?|vaccines?|"
            r"diseases?|side effects?|therapy|clinical|infections?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.TRAVEL,
        re.compile(
            r"\b(flights?|visas?|itiner(ary|aries)|hotels?|tourists?|travel(ling|ing)?|"
            r"passports?|airlines?|things to do in)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.SCIENCE,
        re.compile(
            r"\b(research|stud(y|ies)|papers?|physics|chemistry|biology|astronomy|"
            r"experiments?|scientists?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.PRODUCT,
        re.compile(
            r"\b(iphone|android|laptop|phone|gadget|review|specs?|buy|best \w+ for|"
            r"vs\.?|comparison)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.COMPANY,
        re.compile(
            r"\b(compan(y|ies)|startups?|ceo|acquisitions?|funding|revenue|headquarters)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.TECHNOLOGY,
        re.compile(
            r"\b(ai|machine learning|llm|chip|hardware|software|cloud|cyber ?security)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.EDUCATION,
        re.compile(
            r"\b(courses?|tutorials?|universit(y|ies)|degrees?|exams?|syllabus|learn|how to)\b",
            re.IGNORECASE,
        ),
    ),
    (
        SearchType.NEWS,
        re.compile(
            r"\b(news|headlines?|breaking|announced|elections?|war|reported)\b", re.IGNORECASE
        ),
    ),
)

_CLASSIFIER_SYSTEM_PROMPT: Final[str] = (
    "You decide whether answering a user's message requires a live web search.\n"
    "Search is needed for: current events, prices, scores, releases, weather, "
    "anything time-sensitive, niche facts, named products or companies, and "
    "anything you would otherwise guess at.\n"
    "Search is NOT needed for: greetings, small talk, statements about the user, "
    "opinions, creative writing, translation, maths, or explaining stable "
    "concepts you already know well.\n"
    "Reply with JSON only, no prose, matching exactly:\n"
    '{"needs_search": true|false, "category": "<category>", "query": "<search query>", '
    '"reason": "<max 12 words>", "confidence": 0.0-1.0}\n'
    "category must be one of: web, news, technology, programming, company, product, "
    "medical, education, travel, finance, sports, science.\n"
    "query must be a concise standalone search query; when needs_search is false, "
    "repeat the user's message."
)


class SearchDecisionService(BaseService):
    """Classifies whether a message needs the live web."""

    def __init__(self, *, groq: GroqService, config: Settings | None = None) -> None:
        """Bind the service to the classifier's model client.

        Args:
            groq: Client used for the classification call.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(config=config)
        self.groq = groq

    async def decide(
        self,
        message: str,
        *,
        force_search: bool = False,
        search_enabled: bool = True,
        category: SearchType | None = None,
    ) -> SearchDecision:
        """Decide whether ``message`` should be answered from the web.

        Args:
            message: The user's message.
            force_search: Skip the decision and search anyway.
            search_enabled: When ``False``, never search.
            category: Force a topical category instead of inferring one.

        Returns:
            The decision, including the query that would be searched.
        """
        cleaned = message.strip()

        if not search_enabled:
            return SearchDecision(
                needs_search=False,
                category=category or SearchType.WEB,
                query=cleaned,
                reason="Search disabled for this request.",
                confidence=1.0,
                decided_by="override",
            )

        if force_search:
            return SearchDecision(
                needs_search=True,
                category=category or self.infer_category(cleaned),
                query=cleaned,
                reason="Search requested by the caller.",
                confidence=1.0,
                decided_by="override",
            )

        if (ruled := self._decide_by_rule(cleaned, category)) is not None:
            log.info(
                "Search decision by rule: needs_search={} ({})", ruled.needs_search, ruled.reason
            )
            return ruled

        decided = await self._decide_by_model(cleaned, category)
        log.info(
            "Search decision by model: needs_search={} category={} ({})",
            decided.needs_search,
            decided.category.value,
            decided.reason,
        )
        return decided

    def infer_category(self, message: str) -> SearchType:
        """Return the topical category a message most resembles.

        Args:
            message: The user's message.

        Returns:
            The first matching category, or :attr:`SearchType.WEB`.
        """
        for category, pattern in _CATEGORY_PATTERNS:
            if pattern.search(message):
                return category
        return SearchType.WEB

    # ------------------------------------------------------------------
    # Stage one: rules
    # ------------------------------------------------------------------
    def _decide_by_rule(self, message: str, category: SearchType | None) -> SearchDecision | None:
        """Settle the obvious cases without calling a model.

        Args:
            message: The cleaned user message.
            category: Caller-forced category, if any.

        Returns:
            A decision, or ``None`` when no rule applies.
        """
        normalised = message.rstrip("!.?").strip().lower()

        if not normalised:
            return self._no_search(message, "Empty message.", category)
        if normalised in _SMALL_TALK:
            return self._no_search(message, "Greeting or small talk.", category)
        if any(pattern.search(message) for pattern in _PERSONAL_PATTERNS):
            return self._no_search(message, "About the user or the assistant.", category)
        if any(pattern.search(message) for pattern in _SELF_CONTAINED_PATTERNS):
            return self._no_search(message, "Works on text the user supplied.", category)

        if any(pattern.search(message) for pattern in _TIME_SENSITIVE):
            return SearchDecision(
                needs_search=True,
                category=category or self.infer_category(message),
                query=message,
                reason="Asks for current information.",
                confidence=0.9,
                decided_by="rule",
            )

        if len(message) > _MAX_CLASSIFIABLE_CHARS:
            return self._no_search(message, "Too long to be a lookup.", category)
        return None

    @staticmethod
    def _no_search(message: str, reason: str, category: SearchType | None) -> SearchDecision:
        """Build a negative decision."""
        return SearchDecision(
            needs_search=False,
            category=category or SearchType.WEB,
            query=message,
            reason=reason,
            confidence=0.95,
            decided_by="rule",
        )

    # ------------------------------------------------------------------
    # Stage two: the classifier
    # ------------------------------------------------------------------
    async def _decide_by_model(self, message: str, category: SearchType | None) -> SearchDecision:
        """Ask the small model to classify a message.

        A classifier failure must not fail the request, so an unusable answer
        falls back to replying directly.

        Args:
            message: The cleaned user message.
            category: Caller-forced category, if any.

        Returns:
            The decision.
        """
        if not self.groq.is_available:
            return self._no_search(message, "No classifier available.", category)

        try:
            completion = await self.groq.complete(
                [
                    {"role": "system", "content": _CLASSIFIER_SYSTEM_PROMPT},
                    {"role": "user", "content": message},
                ],
                model=self.settings.SEARCH_DECISION_MODEL,
                temperature=0.0,
                max_tokens=160,
            )
        except QuerylyError as exc:
            log.warning(
                "Search classifier unavailable ({}); answering directly", exc.error_code.value
            )
            return self._no_search(message, "Classifier unavailable.", category)

        parsed = _parse_verdict(completion.content)
        if parsed is None:
            log.warning("Search classifier returned an unparsable verdict; answering directly")
            return self._no_search(message, "Classifier verdict unreadable.", category)

        needs_search = bool(parsed.get("needs_search"))
        query = str(parsed.get("query") or message).strip() or message
        return SearchDecision(
            needs_search=needs_search,
            category=category or _coerce_category(parsed.get("category"), message, self),
            query=query,
            reason=str(parsed.get("reason") or "Classified by the model.")[:120],
            confidence=_clamp_confidence(parsed.get("confidence")),
            decided_by="model",
        )


def _parse_verdict(content: str) -> dict[str, Any] | None:
    """Extract the JSON verdict from a classifier reply.

    Small models sometimes wrap JSON in prose or a code fence, so the first
    balanced object in the reply is used.

    Args:
        content: The raw classifier reply.

    Returns:
        The decoded object, or ``None`` when none could be read.
    """
    text = content.strip()
    if not text:
        return None

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None

    try:
        decoded = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _coerce_category(value: Any, message: str, service: SearchDecisionService) -> SearchType:
    """Return a valid category, falling back to pattern inference.

    Args:
        value: The classifier's category, which may be missing or invalid.
        message: The user's message, used for the fallback.
        service: Service providing the pattern-based inference.

    Returns:
        A category the search module recognises.
    """
    try:
        category = SearchType(str(value).strip().lower())
    except ValueError:
        return service.infer_category(message)
    return category if category.is_web_topic else service.infer_category(message)


def _clamp_confidence(value: Any) -> float:
    """Return a confidence clamped to ``[0, 1]``, defaulting to ``0.5``."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


__all__ = ["SearchDecisionService"]
