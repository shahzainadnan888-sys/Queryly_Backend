"""Ranking nearby places.

Distance alone makes a poor ordering. The nearest pin is often an unnamed node
with no phone, no address and no hours, while the shop fifty metres further on
is fully described and actually reachable. The default ordering therefore
blends three signals — proximity, how completely the entry is described, and
how well known the place appears to be — while the explicit orderings
(distance, rating, name) remain available for clients that want them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from app.core.config import Settings
from app.core.constants import (
    PLACE_WEIGHT_COMPLETENESS,
    PLACE_WEIGHT_DISTANCE,
    PLACE_WEIGHT_POPULARITY,
)
from app.core.logging import get_logger
from app.schemas.location import BusinessResult, PlaceSortOrder
from app.services.base import BaseService

log = get_logger(__name__)

#: Fields that make an entry useful to a person, and what each is worth.
_COMPLETENESS_WEIGHTS: Final[dict[str, float]] = {
    "address": 0.2,
    "city": 0.1,
    "phone": 0.25,
    "website": 0.2,
    "opening_hours": 0.25,
}

#: Tags suggesting a place is established rather than a bare pin.
_POPULARITY_TAGS: Final[tuple[tuple[str, float], ...]] = (
    ("brand", 0.3),
    ("operator", 0.15),
    ("wikidata", 0.25),
    ("wikipedia", 0.15),
    ("stars", 0.1),
    ("description", 0.05),
)


class BusinessRankingService(BaseService):
    """Scores and orders the places a search returned."""

    def __init__(self, *, config: Settings | None = None) -> None:
        """Bind the service to the configured weights."""
        super().__init__(config=config)

    def rank(
        self,
        results: Sequence[BusinessResult],
        *,
        radius_meters: int,
        sort_by: PlaceSortOrder = PlaceSortOrder.RELEVANCE,
        limit: int | None = None,
        keyword: str | None = None,
    ) -> list[BusinessResult]:
        """Score, order and trim a set of places.

        Args:
            results: Normalised places from the provider.
            radius_meters: Radius the search used, which sets the distance scale.
            sort_by: Requested ordering.
            limit: Maximum number of places to keep.
            keyword: Optional text that must appear in the name.

        Returns:
            The ranked places, best first.
        """
        if not results:
            return []

        candidates = self.filter_by_keyword(results, keyword) if keyword else list(results)
        scored = [self._score(place, radius_meters=radius_meters) for place in candidates]
        ordered = self._sort(scored, sort_by)
        top = ordered[: limit or self.settings.NEARBY_MAX_RESULTS]

        log.debug("Ranked {} place(s) down to {} (sort={})", len(results), len(top), sort_by.value)
        return top

    @staticmethod
    def filter_by_keyword(results: Sequence[BusinessResult], keyword: str) -> list[BusinessResult]:
        """Keep only places whose name or address mentions ``keyword``.

        A keyword that matches nothing is ignored rather than emptying the list:
        the category search already found the right kind of place, and an
        over-specific word should not hide all of them.

        Args:
            results: Places to filter.
            keyword: Text to look for.

        Returns:
            The matching places, or all of them when nothing matched.
        """
        needle = keyword.strip().lower()
        if not needle:
            return list(results)

        matched = [
            place
            for place in results
            if needle in place.name.lower() or needle in (place.address or "").lower()
        ]
        return matched or list(results)

    @staticmethod
    def filter_open_now(results: Sequence[BusinessResult]) -> list[BusinessResult]:
        """Keep places known to be open, and those that do not say.

        A place with no opening hours is kept: OpenStreetMap coverage is
        patchy, and hiding every untagged entry would empty most searches.

        Args:
            results: Places to filter.

        Returns:
            The places that are not known to be closed.
        """
        return [
            place
            for place in results
            if place.opening_hours is None or place.opening_hours.open_now is not False
        ]

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def _score(self, place: BusinessResult, *, radius_meters: int) -> BusinessResult:
        """Return a copy of ``place`` with its signals and blend filled in."""
        proximity = self.proximity(place.distance_meters, radius_meters=radius_meters)
        completeness = self.completeness(place)
        popularity = self.popularity(place)
        blended = (
            PLACE_WEIGHT_DISTANCE * proximity
            + PLACE_WEIGHT_COMPLETENESS * completeness
            + PLACE_WEIGHT_POPULARITY * popularity
        )
        return place.model_copy(
            update={
                "completeness": round(completeness, 4),
                "popularity": round(popularity, 4),
                "rank_score": round(min(1.0, max(0.0, blended)), 4),
            }
        )

    @staticmethod
    def proximity(distance_meters: float, *, radius_meters: int) -> float:
        """Score how close a place is, from 1 (here) to 0 (at the edge).

        Args:
            distance_meters: Distance from the search centre.
            radius_meters: Radius the search used.

        Returns:
            The proximity score.
        """
        if radius_meters <= 0:
            return 0.0
        return max(0.0, min(1.0, 1.0 - (distance_meters / radius_meters)))

    @staticmethod
    def completeness(place: BusinessResult) -> float:
        """Score how much useful detail an entry carries.

        Args:
            place: The place to score.

        Returns:
            A score from 0 (a bare named pin) to 1 (address, city, phone,
            website and hours all present).
        """
        score = 0.0
        if place.address:
            score += _COMPLETENESS_WEIGHTS["address"]
        if place.city:
            score += _COMPLETENESS_WEIGHTS["city"]
        if place.phone:
            score += _COMPLETENESS_WEIGHTS["phone"]
        if place.website:
            score += _COMPLETENESS_WEIGHTS["website"]
        if place.opening_hours:
            score += _COMPLETENESS_WEIGHTS["opening_hours"]
        return min(1.0, score)

    @staticmethod
    def popularity(place: BusinessResult) -> float:
        """Score how established a place appears to be.

        OpenStreetMap has no ratings or review counts, so this reads the tags
        that correlate with a real, known business: a brand, an operator, a
        Wikidata or Wikipedia link, a star rating.

        Args:
            place: The place to score.

        Returns:
            The popularity score.
        """
        score = sum(weight for tag, weight in _POPULARITY_TAGS if place.tags.get(tag))
        if place.rating is not None:
            score += place.rating / 5.0 * 0.2
        return min(1.0, score)

    # ------------------------------------------------------------------
    # Ordering
    # ------------------------------------------------------------------
    @staticmethod
    def _sort(results: list[BusinessResult], sort_by: PlaceSortOrder) -> list[BusinessResult]:
        """Order scored places according to the requested ordering."""
        match sort_by:
            case PlaceSortOrder.DISTANCE:
                return sorted(results, key=lambda place: place.distance_meters)
            case PlaceSortOrder.NAME:
                return sorted(results, key=lambda place: place.name.casefold())
            case PlaceSortOrder.RATING:
                # Places without a rating fall behind those that have one,
                # ordered among themselves by the blended score.
                return sorted(
                    results,
                    key=lambda place: (
                        place.rating is not None,
                        place.rating or 0.0,
                        place.rank_score,
                    ),
                    reverse=True,
                )
            case _:
                return sorted(results, key=lambda place: place.rank_score, reverse=True)


__all__ = ["BusinessRankingService"]
