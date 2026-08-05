"""Ranking listings against what a customer said they want.

A customer states preferences loosely — "around 15 million", "three bedrooms",
"somewhere near DHA" — and a filter treats every one of those as a hard edge. A
flat at 15.4 million disappears from a 15-million search even though it is
exactly what they meant.

So the constraints are *scored* rather than filtered. Each signal returns a
value between 0 and 1, the signals are blended by the weights in
:mod:`app.core.constants`, and the best listings come back with an explanation
of why they scored well — which is also what the assistant reads aloud.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.common.enums import ListingType, PropertyType
from app.core.config import Settings
from app.core.constants import (
    BUDGET_TOLERANCE,
    DEFAULT_RECOMMENDATION_LIMIT,
    MAX_RECOMMENDATION_LIMIT,
    PROPERTY_WEIGHT_BUDGET,
    PROPERTY_WEIGHT_KEYWORDS,
    PROPERTY_WEIGHT_LOCATION,
    PROPERTY_WEIGHT_ROOMS,
    RENT_BUDGET_CEILING,
)
from app.models.property import Property
from app.repositories.property_repository import PropertyRepository
from app.services.base import BaseService

#: How many listings are scored before the best are returned. Wide enough that
#: the ranking has something to choose between, small enough to stay one query.
_CANDIDATE_POOL = 120


@dataclass(frozen=True, slots=True)
class PropertyPreferences:
    """What a customer has told us they are looking for.

    Every field is optional: a customer who has said only "I want to rent" gets
    ranked results too, just with fewer signals contributing.
    """

    city: str | None = None
    areas: tuple[str, ...] = field(default_factory=tuple)
    budget: Decimal | None = None
    listing_type: ListingType | None = None
    property_types: tuple[PropertyType, ...] = field(default_factory=tuple)
    bedrooms: int | None = None
    bathrooms: int | None = None
    min_area_sqft: int | None = None
    keywords: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        """Whether nothing at all has been expressed."""
        return not any(
            (
                self.city,
                self.areas,
                self.budget,
                self.listing_type,
                self.property_types,
                self.bedrooms,
                self.bathrooms,
                self.min_area_sqft,
                self.keywords,
            )
        )


@dataclass(frozen=True, slots=True)
class ScoredProperty:
    """One listing with its relevance score and the reasons behind it."""

    listing: Property
    score: float
    reasons: tuple[str, ...]


class RecommendationService(BaseService):
    """Scores the catalogue against a customer's stated preferences."""

    def __init__(
        self,
        properties: PropertyRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the repository the candidate pool is drawn from.

        Args:
            properties: Catalogue repository.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=properties.session, config=config)
        self.properties = properties

    async def recommend(
        self,
        preferences: PropertyPreferences,
        *,
        limit: int = DEFAULT_RECOMMENDATION_LIMIT,
    ) -> list[ScoredProperty]:
        """Return the listings that best match a customer's preferences.

        Args:
            preferences: What the customer has said they want.
            limit: Largest number of recommendations to return.

        Returns:
            The best matches, strongest first. Empty when the catalogue holds
            nothing in the requested city or listing type at all — the one case
            where scoring cannot rescue the answer.
        """
        capped = max(1, min(limit, MAX_RECOMMENDATION_LIMIT))
        listing_type = preferences.listing_type or self._infer_listing_type(preferences.budget)

        candidates = await self.properties.candidates_for_recommendation(
            limit=_CANDIDATE_POOL,
            city=preferences.city,
            listing_type=listing_type,
            property_types=preferences.property_types or None,
            max_price=preferences.budget,
            min_bedrooms=preferences.bedrooms,
        )
        if not candidates:
            # The hard filters excluded everything. Widen to the city alone
            # before giving up: "no three-bed villas in Peshawar" is still
            # better answered with what Peshawar does have than with silence.
            candidates = await self.properties.candidates_for_recommendation(
                limit=_CANDIDATE_POOL,
                city=preferences.city,
                listing_type=listing_type,
            )
        if not candidates:
            return []

        scored = [self._score(listing, preferences) for listing in candidates]
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:capped]

    @staticmethod
    def _infer_listing_type(budget: Decimal | None) -> ListingType | None:
        """Guess whether a budget describes a purchase or a monthly rent.

        A sale price and a rent are different units, so ranking both against
        one budget makes the budget signal meaningless — a flat at 130,000 a
        month would score full marks against a 40,000,000 purchase budget and
        outrank every house the customer could actually buy.

        Splitting on magnitude is unambiguous in these cities: no rent reaches
        a million a month, and nothing sells for less.

        Args:
            budget: What the customer said they could spend, if anything.

        Returns:
            The inferred listing type, or ``None`` when no budget was given and
            there is nothing to infer from.
        """
        if budget is None:
            return None
        return ListingType.RENT if budget < RENT_BUDGET_CEILING else ListingType.SALE

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------
    def _score(self, listing: Property, preferences: PropertyPreferences) -> ScoredProperty:
        """Blend every signal into one score for a listing.

        Signals that a customer expressed no preference about are dropped
        entirely and their weight is redistributed, rather than being scored as
        a neutral 0.5. Scoring an unstated preference would let a listing that
        matches nothing outrank one that matches everything the customer
        actually said.

        Args:
            listing: The listing to score.
            preferences: What the customer wants.

        Returns:
            The listing with its score and human-readable reasons.
        """
        signals: list[tuple[float, float]] = []
        reasons: list[str] = []

        if preferences.budget is not None:
            value, reason = self._budget_signal(listing, preferences.budget)
            signals.append((value, PROPERTY_WEIGHT_BUDGET))
            if reason:
                reasons.append(reason)

        if preferences.city or preferences.areas:
            value, reason = self._location_signal(listing, preferences)
            signals.append((value, PROPERTY_WEIGHT_LOCATION))
            if reason:
                reasons.append(reason)

        if preferences.bedrooms is not None or preferences.bathrooms is not None:
            value, reason = self._rooms_signal(listing, preferences)
            signals.append((value, PROPERTY_WEIGHT_ROOMS))
            if reason:
                reasons.append(reason)

        if preferences.keywords:
            value, reason = self._keyword_signal(listing, preferences.keywords)
            signals.append((value, PROPERTY_WEIGHT_KEYWORDS))
            if reason:
                reasons.append(reason)

        if not signals:
            # Nothing was expressed, so nothing distinguishes the candidates.
            # They arrive cheapest-first, and that ordering is as good an
            # answer as any — a flat 0.5 keeps it.
            return ScoredProperty(listing=listing, score=0.5, reasons=())

        total_weight = sum(weight for _, weight in signals)
        score = sum(value * weight for value, weight in signals) / total_weight

        if preferences.property_types and listing.property_type in preferences.property_types:
            reasons.append(f"Matches the {listing.property_type.value} you asked for")

        return ScoredProperty(listing=listing, score=round(score, 4), reasons=tuple(reasons))

    @staticmethod
    def _budget_signal(listing: Property, budget: Decimal) -> tuple[float, str | None]:
        """Score how well a price fits a budget.

        Anything at or under budget scores full marks. Above it the score falls
        away smoothly, reaching zero at double the budget, so a listing 5% over
        stays competitive and one 90% over does not.

        Args:
            listing: The listing being scored.
            budget: What the customer said they could spend.

        Returns:
            The score and a reason, when there is one worth stating.
        """
        if budget <= 0:
            return 0.5, None

        ratio = float(listing.price / budget)
        if ratio <= 1.0:
            headroom = 1.0 - ratio
            reason = (
                "Comfortably within your budget"
                if headroom > 0.15
                else "Right at the top of your budget"
            )
            return 1.0, reason
        if ratio <= 1.0 + BUDGET_TOLERANCE:
            return 0.85, "Just over your budget, but close"
        if ratio >= 2.0:
            return 0.0, None
        # Linear decay from 0.85 at the tolerance edge to 0 at twice the budget.
        span = 2.0 - (1.0 + BUDGET_TOLERANCE)
        return round(0.85 * (2.0 - ratio) / span, 4), None

    @staticmethod
    def _location_signal(
        listing: Property, preferences: PropertyPreferences
    ) -> tuple[float, str | None]:
        """Score how well a listing's location matches what was asked for.

        A named neighbourhood is the strongest signal, the right city is a
        partial one, and the wrong city scores nothing.

        Args:
            listing: The listing being scored.
            preferences: What the customer wants.

        Returns:
            The score and a reason, when there is one worth stating.
        """
        listing_area = listing.area.lower()
        for area in preferences.areas:
            wanted = area.strip().lower()
            if wanted and (wanted in listing_area or listing_area in wanted):
                return 1.0, f"In {listing.area}, the area you mentioned"

        if preferences.city and listing.city.lower() == preferences.city.strip().lower():
            if preferences.areas:
                return 0.6, f"In {listing.city}, though not in the area you named"
            return 1.0, f"In {listing.city}"

        if preferences.city:
            return 0.0, None
        return 0.5, None

    @staticmethod
    def _rooms_signal(
        listing: Property, preferences: PropertyPreferences
    ) -> tuple[float, str | None]:
        """Score how well the room count matches.

        A listing with no bedroom count — a plot, an office — cannot satisfy a
        bedroom requirement, and scores zero rather than being treated as a
        near miss.

        Args:
            listing: The listing being scored.
            preferences: What the customer wants.

        Returns:
            The score and a reason, when there is one worth stating.
        """
        if preferences.bedrooms is None and preferences.bathrooms is None:
            return 0.5, None

        scores: list[float] = []
        reason: str | None = None

        if preferences.bedrooms is not None:
            if listing.bedrooms is None:
                return 0.0, None
            gap = abs(listing.bedrooms - preferences.bedrooms)
            if gap == 0:
                scores.append(1.0)
                reason = f"Has the {listing.bedrooms} bedrooms you wanted"
            elif gap == 1:
                scores.append(0.7)
                reason = f"Has {listing.bedrooms} bedrooms, one off what you asked"
            elif gap == 2:
                scores.append(0.35)
            else:
                scores.append(0.0)

        if preferences.bathrooms is not None:
            if listing.bathrooms is None:
                scores.append(0.0)
            else:
                gap = abs(listing.bathrooms - preferences.bathrooms)
                scores.append(max(0.0, 1.0 - gap * 0.3))

        return round(sum(scores) / len(scores), 4), reason

    @staticmethod
    def _keyword_signal(listing: Property, keywords: tuple[str, ...]) -> tuple[float, str | None]:
        """Score how many of the customer's words the listing text carries.

        Args:
            listing: The listing being scored.
            keywords: Terms drawn from what the customer said.

        Returns:
            The proportion of terms found, and a reason naming the matches.
        """
        haystack = " ".join(
            (
                listing.title,
                listing.description,
                listing.area,
                listing.city,
                " ".join(str(mark) for mark in listing.nearby_landmarks),
                " ".join(str(name) for name in listing.amenities if listing.amenities[name]),
            )
        ).lower()

        hits = [word for word in keywords if word.strip() and word.strip().lower() in haystack]
        if not hits:
            return 0.0, None

        reason = f"Mentions {', '.join(hits[:3])}"
        return round(len(hits) / len(keywords), 4), reason


__all__ = ["PropertyPreferences", "RecommendationService", "ScoredProperty"]
