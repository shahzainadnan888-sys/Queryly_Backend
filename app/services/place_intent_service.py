"""Deciding whether a message is asking for somewhere to go.

The same two-stage shape the web-search decision uses, applied to places.

**Rules first.** "Find electricians near me" names its category outright, and
"my sink is leaking" describes a problem a trade solves — both are settled from
a table with no model call at all. This is what makes the common cases instant.

**The classifier second.** Anything the table cannot settle goes to a small,
fast model that answers with a strict JSON verdict naming one of the supported
categories. A classifier failure means the message is answered normally rather
than blocking the turn.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

from app.common.places import PlaceCategory, category_from_text
from app.core.config import Settings
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger
from app.schemas.location import PlaceIntent
from app.services.base import BaseService
from app.services.groq_service import GroqService

log = get_logger(__name__)

#: Wording that asks for something in the vicinity.
_PROXIMITY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\bnear(by| me| here| my)?\b", re.IGNORECASE),
    re.compile(r"\baround (me|here|my)\b", re.IGNORECASE),
    re.compile(r"\bclose (to me|by)\b", re.IGNORECASE),
    re.compile(r"\bin my (area|neighbou?rhood|city|town)\b", re.IGNORECASE),
    re.compile(
        r"\bwithin \d+\s?(km|kilometers?|kilometres?|m|meters?|metres?|miles?)\b", re.IGNORECASE
    ),
    re.compile(r"\bwalking distance\b", re.IGNORECASE),
)

#: Wording that asks to be pointed at a place, even without "near me".
_SEEKING_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^\s*(find|show|list|locate|get) (me )?(a|an|the|some)?\s*\w+", re.IGNORECASE),
    re.compile(r"\bi need (a|an|some)\b", re.IGNORECASE),
    re.compile(r"\bi'?m looking for (a|an|some)\b", re.IGNORECASE),
    re.compile(r"\bwhere (can i (find|get|buy)|is the nearest)\b", re.IGNORECASE),
    re.compile(r"\b(nearest|closest)\b", re.IGNORECASE),
    re.compile(r"\brecommend (a|an|some)\b", re.IGNORECASE),
)

#: Wording that means "explain", not "take me there".
_INFORMATIONAL_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^\s*(what|who|why|when|how) (is|are|was|were|do|does|did)\b", re.IGNORECASE),
    re.compile(r"^\s*(explain|define|compare|summari[sz]e|translate)\b", re.IGNORECASE),
    re.compile(r"\bhistory of\b|\bdefinition of\b|\bmeaning of\b", re.IGNORECASE),
)

#: Radius phrases the user can state outright, normalised to metres.
_RADIUS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\bwithin\s+(\d+(?:\.\d+)?)\s*(km|kilometers?|kilometres?|m|meters?|metres?|miles?)\b",
    re.IGNORECASE,
)
_METRES_PER_UNIT: Final[dict[str, float]] = {"km": 1000.0, "m": 1.0, "mile": 1609.34}

_CLASSIFIER_SYSTEM_PROMPT: Final[str] = (
    "You decide whether a user's message is asking to be pointed at a nearby "
    "place or business.\n"
    "Answer yes for: asking for a shop, service, trade, restaurant, hotel, "
    "clinic, station or similar; and for describing a problem that a local "
    "trade fixes, such as a leaking sink (plumber) or a broken car (mechanic).\n"
    "Answer no for: general knowledge, explanations, opinions, chit-chat, "
    "current events, or anything answered without going anywhere.\n"
    "Reply with JSON only, no prose, matching exactly:\n"
    '{"needs_places": true|false, "category": "<category>", "keyword": "<optional name>", '
    '"reason": "<max 12 words>", "confidence": 0.0-1.0}\n'
    "category must be one of: plumber, electrician, mechanic, barber, salon, "
    "restaurant, cafe, coffee_shop, hotel, airbnb, hospital, clinic, pharmacy, "
    "bank, atm, mosque, church, school, university, shopping_mall, supermarket, "
    "property_agency, rental_home, apartment, gym, coworking_space, "
    "petrol_station, taxi_service, bus_stop, train_station, airport, "
    "police_station, government_office, post_office.\n"
    "When needs_places is false, set category to null."
)


class PlaceIntentService(BaseService):
    """Classifies whether a message wants a nearby place."""

    def __init__(self, *, groq: GroqService, config: Settings | None = None) -> None:
        """Bind the service to the classifier's model client.

        Args:
            groq: Client used for the classification call.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(config=config)
        self.groq = groq

    async def detect(
        self,
        message: str,
        *,
        force: bool = False,
        enabled: bool = True,
        category: PlaceCategory | None = None,
    ) -> PlaceIntent:
        """Decide whether ``message`` is asking for a nearby place.

        Args:
            message: The user's message.
            force: Skip the decision and treat it as a place request.
            enabled: When ``False``, never treat it as a place request.
            category: Force a category instead of inferring one.

        Returns:
            The intent, including the category to search for.
        """
        cleaned = message.strip()

        if not enabled:
            return self._no_places(cleaned, "Place search disabled for this request.", "override")

        if force:
            return PlaceIntent(
                needs_places=True,
                category=category or category_from_text(cleaned) or PlaceCategory.RESTAURANT,
                keyword=None,
                radius_meters=self.radius_from_text(cleaned),
                reason="Place search requested by the caller.",
                confidence=1.0,
                decided_by="override",
            )

        if (ruled := self._decide_by_rule(cleaned, category)) is not None:
            log.info(
                "Place intent by rule: needs_places={} category={} ({})",
                ruled.needs_places,
                ruled.category.value if ruled.category else None,
                ruled.reason,
            )
            return ruled

        decided = await self._decide_by_model(cleaned, category)
        log.info(
            "Place intent by model: needs_places={} category={} ({})",
            decided.needs_places,
            decided.category.value if decided.category else None,
            decided.reason,
        )
        return decided

    def radius_from_text(self, message: str) -> int | None:
        """Return the radius a message asks for, in metres.

        Args:
            message: The user's message.

        Returns:
            The radius, or ``None`` when the message does not state one.
        """
        match = _RADIUS_PATTERN.search(message)
        if not match:
            return None

        amount = float(match.group(1))
        unit = match.group(2).lower()
        if unit.startswith("km") or unit.startswith("kilomet"):
            metres = amount * _METRES_PER_UNIT["km"]
        elif unit.startswith("mile"):
            metres = amount * _METRES_PER_UNIT["mile"]
        else:
            metres = amount
        return max(50, min(int(metres), self.settings.NEARBY_MAX_RADIUS_METERS))

    # ------------------------------------------------------------------
    # Stage one: rules
    # ------------------------------------------------------------------
    def _decide_by_rule(self, message: str, category: PlaceCategory | None) -> PlaceIntent | None:
        """Settle the obvious cases without calling a model.

        Args:
            message: The cleaned user message.
            category: Caller-forced category, if any.

        Returns:
            An intent, or ``None`` when no rule applies.
        """
        if not message:
            return self._no_places(message, "Empty message.", "rule")

        named = category or category_from_text(message)
        wants_nearby = any(pattern.search(message) for pattern in _PROXIMITY_PATTERNS)
        is_seeking = any(pattern.search(message) for pattern in _SEEKING_PATTERNS)
        is_informational = any(pattern.search(message) for pattern in _INFORMATIONAL_PATTERNS)

        # "What is a plumber?" names a category but asks for an explanation.
        if is_informational and not wants_nearby:
            return self._no_places(message, "Asks for an explanation.", "rule")

        if named is not None and (wants_nearby or is_seeking):
            return PlaceIntent(
                needs_places=True,
                category=named,
                keyword=None,
                radius_meters=self.radius_from_text(message),
                reason=f"Asks for a nearby {named.label}.",
                confidence=0.95,
                decided_by="rule",
            )

        # A described problem implies the trade that fixes it, even with no
        # "near me": "my sink is leaking" is a request for a plumber.
        if named is not None and category_from_text(message) is named and _is_symptom(message):
            return PlaceIntent(
                needs_places=True,
                category=named,
                keyword=None,
                radius_meters=self.radius_from_text(message),
                reason=f"Describes a problem a {named.label} solves.",
                confidence=0.85,
                decided_by="rule",
            )

        if wants_nearby and named is not None:
            return PlaceIntent(
                needs_places=True,
                category=named,
                keyword=None,
                radius_meters=self.radius_from_text(message),
                reason="Asks for something nearby.",
                confidence=0.9,
                decided_by="rule",
            )
        return None

    @staticmethod
    def _no_places(message: str, reason: str, decided_by: str) -> PlaceIntent:
        """Build a negative intent."""
        del message
        return PlaceIntent(
            needs_places=False,
            category=None,
            keyword=None,
            radius_meters=None,
            reason=reason,
            confidence=0.9,
            decided_by=decided_by,  # type: ignore[arg-type]
        )

    # ------------------------------------------------------------------
    # Stage two: the classifier
    # ------------------------------------------------------------------
    async def _decide_by_model(self, message: str, category: PlaceCategory | None) -> PlaceIntent:
        """Ask the small model whether a message wants a nearby place.

        Args:
            message: The cleaned user message.
            category: Caller-forced category, if any.

        Returns:
            The intent; a classifier failure yields a negative one.
        """
        if not self.groq.is_available:
            return self._no_places(message, "No classifier available.", "rule")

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
                "Place classifier unavailable ({}); answering normally", exc.error_code.value
            )
            return self._no_places(message, "Classifier unavailable.", "rule")

        parsed = _parse_verdict(completion.content)
        if parsed is None:
            log.warning("Place classifier returned an unparsable verdict; answering normally")
            return self._no_places(message, "Classifier verdict unreadable.", "rule")

        if not parsed.get("needs_places"):
            return PlaceIntent(
                needs_places=False,
                category=None,
                keyword=None,
                radius_meters=None,
                reason=str(parsed.get("reason") or "Not a place request.")[:120],
                confidence=_clamp(parsed.get("confidence")),
                decided_by="model",
            )

        resolved = category or _coerce_category(parsed.get("category"), message)
        return PlaceIntent(
            needs_places=resolved is not None,
            category=resolved,
            keyword=_clean_keyword(parsed.get("keyword")),
            radius_meters=self.radius_from_text(message),
            reason=str(parsed.get("reason") or "Classified by the model.")[:120],
            confidence=_clamp(parsed.get("confidence")),
            decided_by="model",
        )


def _is_symptom(message: str) -> bool:
    """Return whether a message reads as a problem rather than a request."""
    from app.common.places import SYMPTOM_KEYWORDS

    lowered = message.lower()
    return any(phrase in lowered for phrase in SYMPTOM_KEYWORDS)


def _parse_verdict(content: str) -> dict[str, Any] | None:
    """Extract the JSON verdict from a classifier reply.

    Args:
        content: The raw classifier reply.

    Returns:
        The decoded object, or ``None`` when none could be read.
    """
    text = content.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        decoded = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _coerce_category(value: Any, message: str) -> PlaceCategory | None:
    """Return a valid category, falling back to keyword inference.

    Args:
        value: The classifier's category, which may be missing or invalid.
        message: The user's message, used for the fallback.

    Returns:
        A supported category, or ``None`` when neither source names one.
    """
    try:
        return PlaceCategory(str(value).strip().lower())
    except ValueError:
        return category_from_text(message)


def _clean_keyword(value: Any) -> str | None:
    """Return a usable keyword from the classifier, or ``None``."""
    if not isinstance(value, str):
        return None
    keyword = value.strip()
    return keyword[:200] if keyword and keyword.lower() not in {"null", "none"} else None


def _clamp(value: Any) -> float:
    """Return a confidence clamped to ``[0, 1]``, defaulting to ``0.5``."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


__all__ = ["PlaceIntentService"]
