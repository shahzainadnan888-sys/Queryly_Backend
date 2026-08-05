"""Deciding what a customer-support message needs, and gathering it.

The model is never asked to answer cold. Before a completion runs, this module
works out what the message is *about*, fetches the structured facts that intent
needs — the house answer to a policy question, real listings for a budget, the
customer's own open tickets — and hands them over as context.

That ordering is the point. An assistant told "we take bank transfer and pay
order" quotes the policy; one asked to answer from memory invents a plausible
one, and a plausible invented refund policy is worse than no answer.

Classification runs rules first and only falls back to the model when the rules
are silent, because most support messages are unambiguous and a network round
trip to learn that "how do I cancel" is about cancelling is wasted latency.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Final

from app.common.enums import ListingType, PropertyType, SupportIntent
from app.core.config import Settings
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger
from app.data.properties import CITIES
from app.repositories.support_repository import SupportTicketRepository
from app.services.base import BaseService
from app.services.knowledge_service import CompanyService, FaqService
from app.services.recommendation_service import (
    PropertyPreferences,
    RecommendationService,
)

log = get_logger(__name__)

#: Listings put in front of the model when a message is about finding property.
_CONTEXT_LISTINGS: Final[int] = 5
#: Recent tickets shown so the assistant does not ask about a known problem.
_CONTEXT_TICKETS: Final[int] = 3

#: Every city and neighbourhood the catalogue covers, lower-cased once at
#: import so matching a message against them is a set probe rather than a
#: rebuild of the vocabulary on every request.
_KNOWN_CITIES: Final[dict[str, str]] = {city.name.lower(): city.name for city in CITIES}
_KNOWN_AREAS: Final[dict[str, str]] = {
    area.name.lower(): area.name for city in CITIES for area in city.neighbourhoods
}

#: Intent rules, tried in order. The first pattern to match wins, so the more
#: specific intents are listed before the general ones — "refund my booking"
#: is about a refund, not about a booking.
_INTENT_RULES: Final[tuple[tuple[SupportIntent, re.Pattern[str]], ...]] = (
    (
        SupportIntent.REFUND,
        re.compile(r"\b(refund|money back|reimburse|charge ?back|get my .*back)\b", re.I),
    ),
    (
        SupportIntent.COMPLAINT,
        re.compile(
            r"\b(complain|complaint|unhappy|terrible|awful|rude|misle(a|d)|wrong "
            r"(info|information)|disappoint)\w*\b",
            re.I,
        ),
    ),
    (
        SupportIntent.HUMAN_AGENT,
        re.compile(
            r"\b(human|real person|agent|representative|speak to (someone|somebody)|"
            r"escalate|manager)\b",
            re.I,
        ),
    ),
    (
        SupportIntent.SCHEDULE_VISIT,
        re.compile(
            r"\b(schedule|book|arrange|set up|reschedule|cancel)\b.{0,24}"
            r"\b(visit|viewing|tour|appointment|see the)\b|"
            r"\b(visit|viewing|tour)\b.{0,20}\b(schedule|book|arrange|when)\b",
            re.I,
        ),
    ),
    (
        SupportIntent.SUPPORT_TICKET,
        re.compile(r"\b(ticket|raise an issue|report (a|an) (issue|problem)|not working)\b", re.I),
    ),
    (
        SupportIntent.COMPANY_INFO,
        re.compile(
            r"\b(your (office|company|address|timing|hours|number|email)|where are you|"
            r"who are you|about (you|your company)|contact you|branch)\b",
            re.I,
        ),
    ),
    (
        SupportIntent.RECOMMENDATION,
        re.compile(
            r"\b(recommend|suggest|best option|what (do you|would you) (recommend|suggest)|"
            r"my budget|i can (spend|afford)|show me something)\b",
            re.I,
        ),
    ),
    (
        SupportIntent.PROPERTY_SEARCH,
        re.compile(
            r"\b(apartment|flat|house|villa|plot|office|shop|propert(y|ies)|rent|rental|"
            r"buy|purchase|bedroom|marla|kanal|sq ?ft)\b",
            re.I,
        ),
    ),
    (
        SupportIntent.FAQ,
        re.compile(
            r"\b(how do i|how can i|what documents|what (are|is) your|can i|do you accept|"
            r"payment method|required|policy|process)\b",
            re.I,
        ),
    ),
)

#: Budget expressions: "15 million", "1.5 crore", "80k", "PKR 25,00,000".
_BUDGET_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:pkr|rs\.?|rupees)?\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*"
    r"(k|thousand|lac|lakh|lakhs|m|million|cr|crore|crores|arab|billion)?",
    re.I,
)

#: Multipliers for the units a Pakistani buyer actually quotes.
_BUDGET_UNITS: Final[dict[str, int]] = {
    "k": 1_000,
    "thousand": 1_000,
    "lac": 100_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "m": 1_000_000,
    "million": 1_000_000,
    "cr": 10_000_000,
    "crore": 10_000_000,
    "crores": 10_000_000,
    "arab": 1_000_000_000,
    "billion": 1_000_000_000,
}

#: Smallest figure treated as a budget. Below this the number is almost
#: certainly a bedroom count, a floor or a phase, not an amount of money.
_MIN_BUDGET: Final[int] = 10_000

_BEDROOM_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\d+)\s*(?:-|\s)?\s*(?:bed|bedroom|bhk|br)\b", re.I
)
_BATHROOM_PATTERN: Final[re.Pattern[str]] = re.compile(r"(\d+)\s*(?:-|\s)?\s*bath\w*\b", re.I)

_RENT_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b(rent|rental|lease|tenant|monthly)\b", re.I)
_BUY_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b(buy|purchase|sale|own|invest)\w*\b", re.I)

#: Words that map onto a property type in the catalogue.
_TYPE_WORDS: Final[tuple[tuple[PropertyType, re.Pattern[str]], ...]] = (
    (PropertyType.APARTMENT, re.compile(r"\b(apartment|flat|condo)\w*\b", re.I)),
    (PropertyType.HOUSE, re.compile(r"\b(house|home|bungalow)\w*\b", re.I)),
    (PropertyType.VILLA, re.compile(r"\bvillas?\b", re.I)),
    (PropertyType.PLOT, re.compile(r"\b(plot|land)\w*\b", re.I)),
    (PropertyType.OFFICE, re.compile(r"\b(office|workspace|coworking)\w*\b", re.I)),
    (PropertyType.SHOP, re.compile(r"\b(shop|retail|store|showroom)\w*\b", re.I)),
)

#: Words carrying no signal, dropped before the rest become search keywords.
_STOP_WORDS: Final[frozenset[str]] = frozenset(
    {
        "a",
        "about",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "give",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "like",
        "looking",
        "me",
        "my",
        "need",
        "of",
        "on",
        "or",
        "please",
        "show",
        "some",
        "something",
        "that",
        "the",
        "there",
        "this",
        "to",
        "want",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

#: Longest keyword list carried forward; beyond this they stop discriminating.
_MAX_KEYWORDS: Final[int] = 6

_CLASSIFIER_PROMPT: Final[str] = """\
You classify a customer message to a Pakistani real-estate agency into exactly \
one intent. Reply with the intent name alone, nothing else.

Intents:
- faq: asks about a policy, process, document or requirement
- property_search: wants to find property matching criteria
- recommendation: wants advice on which property suits them
- property_details: asks about a specific property already mentioned
- schedule_visit: wants to book, move or cancel a viewing
- support_ticket: reports a problem needing tracking
- complaint: expresses dissatisfaction with the service
- refund: asks about getting money back
- human_agent: asks to speak to a person
- company_info: asks about the agency itself
- general: anything else, including greetings\
"""


@dataclass(slots=True)
class CustomerMemory:
    """What the conversation has revealed about what the customer wants.

    Accumulated across turns rather than re-read from the latest message alone:
    a customer who said "Lahore" three messages ago and now says "three
    bedrooms" means three bedrooms *in Lahore*, and an extractor that only
    looked at the newest message would lose the city.
    """

    city: str | None = None
    areas: list[str] = field(default_factory=list)
    budget: Decimal | None = None
    listing_type: ListingType | None = None
    property_types: list[PropertyType] = field(default_factory=list)
    bedrooms: int | None = None
    bathrooms: int | None = None
    keywords: list[str] = field(default_factory=list)

    def merge(self, other: CustomerMemory) -> None:
        """Fold a newer reading into this one.

        Newer statements win where they exist, and silence never erases what
        was already established — saying "actually, four bedrooms" changes the
        bedrooms and leaves the city alone.

        Args:
            other: The reading taken from the newer message.
        """
        self.city = other.city or self.city
        self.budget = other.budget or self.budget
        self.listing_type = other.listing_type or self.listing_type
        self.bedrooms = other.bedrooms if other.bedrooms is not None else self.bedrooms
        self.bathrooms = other.bathrooms if other.bathrooms is not None else self.bathrooms

        for area in other.areas:
            if area not in self.areas:
                self.areas.append(area)
        for kind in other.property_types:
            if kind not in self.property_types:
                self.property_types.append(kind)
        for word in other.keywords:
            if word not in self.keywords:
                self.keywords.append(word)
        # Keep the most recent terms: what the customer just said describes
        # what they want now better than what they said five turns ago.
        if len(self.keywords) > _MAX_KEYWORDS:
            del self.keywords[:-_MAX_KEYWORDS]

    def as_preferences(self) -> PropertyPreferences:
        """Return the memory in the shape the recommender expects."""
        return PropertyPreferences(
            city=self.city,
            areas=tuple(self.areas),
            budget=self.budget,
            listing_type=self.listing_type,
            property_types=tuple(self.property_types),
            bedrooms=self.bedrooms,
            bathrooms=self.bathrooms,
            keywords=tuple(self.keywords),
        )

    def describe(self) -> str:
        """Return what is known, as one line for an AI prompt.

        Returns:
            A human-readable summary, or an empty string when nothing is known.
        """
        parts: list[str] = []
        if self.listing_type:
            parts.append(
                "looking to " + ("rent" if self.listing_type is ListingType.RENT else "buy")
            )
        if self.property_types:
            parts.append("interested in " + ", ".join(k.value for k in self.property_types))
        if self.bedrooms is not None:
            parts.append(f"wants {self.bedrooms} bedrooms")
        if self.bathrooms is not None:
            parts.append(f"wants {self.bathrooms} bathrooms")
        if self.budget is not None:
            parts.append(f"budget around PKR {self.budget:,.0f}")
        if self.city:
            parts.append(f"in {self.city}")
        if self.areas:
            parts.append("around " + ", ".join(self.areas))
        return "; ".join(parts)


def extract_memory(message: str) -> CustomerMemory:
    """Read every preference a single message states.

    Args:
        message: What the customer wrote.

    Returns:
        The preferences the message expresses; every field may be empty.
    """
    memory = CustomerMemory()
    lowered = message.lower()

    for needle, name in _KNOWN_CITIES.items():
        if re.search(rf"\b{re.escape(needle)}\b", lowered):
            memory.city = name
            break

    for needle, name in _KNOWN_AREAS.items():
        if needle in lowered:
            memory.areas.append(name)

    memory.budget = _extract_budget(message)

    if _RENT_PATTERN.search(message):
        memory.listing_type = ListingType.RENT
    elif _BUY_PATTERN.search(message):
        memory.listing_type = ListingType.SALE

    for kind, pattern in _TYPE_WORDS:
        if pattern.search(message):
            memory.property_types.append(kind)

    if (match := _BEDROOM_PATTERN.search(message)) is not None:
        memory.bedrooms = int(match.group(1))
    if (match := _BATHROOM_PATTERN.search(message)) is not None:
        memory.bathrooms = int(match.group(1))

    memory.keywords = _extract_keywords(message)
    return memory


def _extract_budget(message: str) -> Decimal | None:
    """Read a money figure from a message.

    Understands the units a Pakistani buyer quotes — lac, crore, k, million —
    so "1.5 crore" is fifteen million rupees rather than one and a half.

    Args:
        message: What the customer wrote.

    Returns:
        The amount in rupees, or ``None`` when the message names none.
    """
    for match in _BUDGET_PATTERN.finditer(message):
        raw, unit = match.group(1), (match.group(2) or "").lower()
        if not raw or raw in {".", ","}:
            continue
        try:
            amount = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue

        if unit:
            amount *= _BUDGET_UNITS[unit]
        elif amount < _MIN_BUDGET:
            # A bare small number is a bedroom count or a phase, not a price.
            continue

        if amount >= _MIN_BUDGET:
            return amount
    return None


def _extract_keywords(message: str) -> list[str]:
    """Return the words in a message worth matching a listing against.

    Args:
        message: What the customer wrote.

    Returns:
        Up to :data:`_MAX_KEYWORDS` distinct significant words.
    """
    words = re.findall(r"[a-zA-Z][a-zA-Z-]{2,}", message.lower())
    seen: dict[str, None] = {}
    for word in words:
        if word not in _STOP_WORDS:
            seen.setdefault(word, None)
    return list(seen)[:_MAX_KEYWORDS]


@dataclass(frozen=True, slots=True)
class SupportContext:
    """What the orchestrator worked out, and what it gathered.

    Attributes:
        intent: What the message is asking for.
        memory: Everything the conversation has revealed.
        context_block: Structured facts to inject into the system prompt, as
            Markdown. Empty when the intent needs none.
        decided_by: ``"rule"`` or ``"model"``, for observability.
    """

    intent: SupportIntent
    memory: CustomerMemory
    context_block: str
    decided_by: str


class CustomerSupportOrchestrator(BaseService):
    """Works out what a support message needs and gathers it."""

    def __init__(
        self,
        *,
        faqs: FaqService,
        company: CompanyService,
        recommendations: RecommendationService,
        tickets: SupportTicketRepository,
        groq: object | None = None,
        config: Settings | None = None,
    ) -> None:
        """Bind the collaborators the orchestrator draws context from.

        Args:
            faqs: The answered-questions library.
            company: The company profile.
            recommendations: Used to find listings matching what was said.
            tickets: Used to read the customer's support history.
            groq: AI client used only when the rules cannot classify. Optional:
                without it, an unclassifiable message falls back to ``GENERAL``
                rather than failing.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=tickets.session, config=config)
        self.faqs = faqs
        self.company = company
        self.recommendations = recommendations
        self.tickets = tickets
        self.groq = groq

    async def prepare(
        self,
        message: str,
        *,
        user_id: uuid.UUID,
        memory: CustomerMemory | None = None,
    ) -> SupportContext:
        """Classify a message and gather the context its intent needs.

        Args:
            message: What the customer wrote.
            user_id: Account the message came from.
            memory: What earlier turns established, when there were any.

        Returns:
            The intent, the updated memory and the context block.
        """
        carried = memory or CustomerMemory()
        carried.merge(extract_memory(message))

        intent, decided_by = await self.classify(message)
        block = await self._gather(intent, message=message, user_id=user_id, memory=carried)

        self.log.debug(
            "Support intent {} (by {}) for account {}", intent.value, decided_by, user_id
        )
        return SupportContext(
            intent=intent,
            memory=carried,
            context_block=block,
            decided_by=decided_by,
        )

    async def classify(self, message: str) -> tuple[SupportIntent, str]:
        """Return the intent a message expresses.

        Args:
            message: What the customer wrote.

        Returns:
            The intent and how it was decided.
        """
        text = message.strip()
        if not text:
            return SupportIntent.GENERAL, "rule"

        for intent, pattern in _INTENT_RULES:
            if pattern.search(text):
                return intent, "rule"

        model_intent = await self._classify_by_model(text)
        if model_intent is not None:
            return model_intent, "model"
        return SupportIntent.GENERAL, "rule"

    async def _classify_by_model(self, message: str) -> SupportIntent | None:
        """Ask the model to classify a message the rules could not.

        A classifier failure must never fail the customer's request, so every
        error path returns ``None`` and the caller falls back to ``GENERAL``.

        Args:
            message: What the customer wrote.

        Returns:
            The intent, or ``None`` when the model is unavailable or unclear.
        """
        client = self.groq
        if client is None or not getattr(client, "is_available", False):
            return None

        try:
            completion = await client.complete(  # type: ignore[attr-defined]
                [
                    {"role": "system", "content": _CLASSIFIER_PROMPT},
                    {"role": "user", "content": message},
                ],
                model=self.settings.SEARCH_DECISION_MODEL,
                temperature=0.0,
                max_tokens=16,
            )
        except QuerylyError as exc:
            log.warning("Support classifier unavailable ({})", exc.error_code.value)
            return None
        except Exception:
            log.opt(exception=True).warning("Support classifier failed unexpectedly")
            return None

        answer = (completion.content or "").strip().lower().replace("-", "_")
        for intent in SupportIntent:
            if intent.value in answer:
                return intent
        return None

    # ------------------------------------------------------------------
    # Context gathering
    # ------------------------------------------------------------------
    async def _gather(
        self,
        intent: SupportIntent,
        *,
        message: str,
        user_id: uuid.UUID,
        memory: CustomerMemory,
    ) -> str:
        """Assemble the facts the model needs for this intent.

        Args:
            intent: What the message is asking for.
            message: What the customer wrote.
            user_id: Account the message came from.
            memory: Everything the conversation has established.

        Returns:
            A Markdown block, or an empty string when nothing is needed.
        """
        sections: list[str] = []

        if summary := memory.describe():
            sections.append(f"## What this customer has told you\n{summary}")

        if intent in (SupportIntent.FAQ, SupportIntent.GENERAL, SupportIntent.SUPPORT_TICKET):
            sections.extend(self._faq_section(message))

        if intent is SupportIntent.COMPANY_INFO:
            sections.append(f"## About the company\n{self.company.summary()}")

        if intent in (
            SupportIntent.PROPERTY_SEARCH,
            SupportIntent.RECOMMENDATION,
            SupportIntent.PROPERTY_DETAILS,
            SupportIntent.SCHEDULE_VISIT,
        ):
            sections.extend(await self._property_section(memory))

        if intent in (
            SupportIntent.SUPPORT_TICKET,
            SupportIntent.COMPLAINT,
            SupportIntent.REFUND,
            SupportIntent.HUMAN_AGENT,
        ):
            sections.extend(await self._history_section(user_id))
            sections.extend(self._faq_section(message))

        if intent is SupportIntent.SCHEDULE_VISIT:
            profile = self.company.profile()
            sections.append(
                "## Visit booking rules\n"
                f"Viewings run {profile.visit_hours[0]} to {profile.visit_hours[1]}, daily. "
                "They need at least two hours' notice and can be booked up to 90 days "
                "ahead. A customer may hold one open viewing per property."
            )

        return "\n\n".join(sections)

    def _faq_section(self, message: str) -> list[str]:
        """Return the house answers most likely to settle the question."""
        entries = self.faqs.context_for(message)
        if not entries:
            return []
        body = "\n\n".join(f"**{entry.question}**\n{entry.answer}" for entry in entries)
        return [
            "## Company policy — answer from this, do not improvise\n" + body,
        ]

    async def _property_section(self, memory: CustomerMemory) -> list[str]:
        """Return real listings matching what the customer described."""
        preferences = memory.as_preferences()
        if preferences.is_empty:
            return []

        matches = await self.recommendations.recommend(preferences, limit=_CONTEXT_LISTINGS)
        if not matches:
            return [
                "## Matching properties\n"
                "Nothing in the catalogue matches what they described. Say so plainly "
                "and offer to widen the search rather than inventing a listing."
            ]

        lines = [
            f"- **{item.listing.title}** — PKR {item.listing.price:,.0f}"
            f"{'/month' if item.listing.is_rental else ''}, "
            f"{item.listing.area}, {item.listing.city}; "
            f"{item.listing.area_sqft:,} sq ft"
            + (f", {item.listing.bedrooms} bed" if item.listing.bedrooms else "")
            + (f", {item.listing.bathrooms} bath" if item.listing.bathrooms else "")
            + f" (id `{item.listing.id}`)"
            + (f" — {'; '.join(item.reasons)}" if item.reasons else "")
            for item in matches
        ]
        return [
            "## Matching properties from the catalogue\n"
            "These are real listings. Quote only these; never invent one.\n" + "\n".join(lines)
        ]

    async def _history_section(self, user_id: uuid.UUID) -> list[str]:
        """Return the customer's recent tickets, so nothing is asked twice."""
        recent = await self.tickets.recent_for_user(user_id, limit=_CONTEXT_TICKETS)
        if not recent:
            return ["## Support history\nThis customer has not raised a ticket before."]

        lines = [
            f"- `{ticket.ticket_number}` — {ticket.subject} "
            f"({ticket.category.value.replace('_', ' ')}, {ticket.status.value})"
            for ticket in recent
        ]
        return ["## This customer's recent tickets\n" + "\n".join(lines)]


__all__ = [
    "CustomerMemory",
    "CustomerSupportOrchestrator",
    "SupportContext",
    "extract_memory",
]
