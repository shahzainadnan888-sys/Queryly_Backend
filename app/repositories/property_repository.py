"""Data access for the property catalogue."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import ColumnElement, and_, func, or_, select

from app.common.enums import ListingType, PropertyStatus, PropertyType
from app.models.property import Property
from app.repositories.base import BaseRepository
from app.schemas.pagination import Page, PaginationParams
from app.utils.pagination import apply_pagination


class PropertyRepository(BaseRepository[Property]):
    """Queries over listed properties.

    The catalogue is read far more than it is written, so the search method
    builds one statement with every requested predicate rather than filtering
    in Python — a budget or bedroom filter that ran after the fetch would page
    over the wrong set and report the wrong total.
    """

    model = Property
    searchable_fields: ClassVar[tuple[str, ...]] = (
        "title",
        "description",
        "city",
        "area",
        "address",
    )
    sortable_fields: ClassVar[set[str] | None] = {
        "created_at",
        "updated_at",
        "price",
        "area_sqft",
        "bedrooms",
        "city",
    }
    filterable_fields: ClassVar[set[str] | None] = {
        "id",
        "city",
        "area",
        "property_type",
        "listing_type",
        "status",
        "bedrooms",
        "bathrooms",
        "furnished",
        "created_at",
    }
    default_order_by: ClassVar[str] = "created_at"

    async def search_catalogue(
        self,
        params: PaginationParams,
        *,
        term: str | None = None,
        city: str | None = None,
        area: str | None = None,
        property_types: Sequence[PropertyType] | None = None,
        listing_type: ListingType | None = None,
        status: PropertyStatus | None = PropertyStatus.AVAILABLE,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        min_bedrooms: int | None = None,
        max_bedrooms: int | None = None,
        min_bathrooms: int | None = None,
        min_area_sqft: int | None = None,
        max_area_sqft: int | None = None,
    ) -> Page[Property]:
        """Return a page of listings matching every supplied criterion.

        Args:
            params: Validated pagination and sorting parameters.
            term: Free-text term matched against title, description and location.
            city: Restrict to one city, matched case-insensitively.
            area: Restrict to one neighbourhood, matched as a prefix so that
                "DHA" finds "DHA Phase 5".
            property_types: Restrict to these physical kinds.
            listing_type: Restrict to sale or rent listings.
            status: Restrict to one availability; ``None`` includes every state.
            min_price: Lowest acceptable price.
            max_price: Highest acceptable price.
            min_bedrooms: Fewest acceptable bedrooms.
            max_bedrooms: Most acceptable bedrooms.
            min_bathrooms: Fewest acceptable bathrooms.
            min_area_sqft: Smallest acceptable covered area.
            max_area_sqft: Largest acceptable covered area.

        Returns:
            A page of matching listings.
        """
        statement = self._select().where(
            *self._criteria(
                term=term,
                city=city,
                area=area,
                property_types=property_types,
                listing_type=listing_type,
                status=status,
                min_price=min_price,
                max_price=max_price,
                min_bedrooms=min_bedrooms,
                max_bedrooms=max_bedrooms,
                min_bathrooms=min_bathrooms,
                min_area_sqft=min_area_sqft,
                max_area_sqft=max_area_sqft,
            )
        )
        total = await self._count_for(statement)
        ordered = apply_pagination(self._ordered(statement, params), params)
        result = await self.session.execute(ordered)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def candidates_for_recommendation(
        self,
        *,
        limit: int,
        city: str | None = None,
        listing_type: ListingType | None = None,
        property_types: Sequence[PropertyType] | None = None,
        max_price: Decimal | None = None,
        min_bedrooms: int | None = None,
    ) -> Sequence[Property]:
        """Return the pool a recommendation is scored over.

        Deliberately wider than the caller's stated constraints on price and
        rooms: the ranking decides how much a near miss costs, and a listing
        just over budget is often the right answer. Only the hard filters —
        city, listing type and availability — are applied here.

        Args:
            limit: Largest pool to score.
            city: Preferred city, when the customer named one.
            listing_type: Whether they are buying or renting.
            property_types: Kinds they expressed interest in.
            max_price: Stated budget, used only to bound the pool generously.
            min_bedrooms: Stated room requirement, bounded the same way.

        Returns:
            Listings to score, cheapest first.
        """
        clauses: list[ColumnElement[bool]] = [Property.status == PropertyStatus.AVAILABLE]
        if city:
            clauses.append(func.lower(Property.city) == city.strip().lower())
        if listing_type is not None:
            clauses.append(Property.listing_type == listing_type)
        if property_types:
            clauses.append(Property.property_type.in_(list(property_types)))
        if max_price is not None:
            # Twice the budget: far enough out that the ranking, not the query,
            # decides a near miss is too expensive.
            clauses.append(Property.price <= max_price * 2)
        if min_bedrooms is not None:
            clauses.append(or_(Property.bedrooms.is_(None), Property.bedrooms >= min_bedrooms - 1))

        result = await self.session.execute(
            select(Property).where(and_(*clauses)).order_by(Property.price.asc()).limit(limit)
        )
        return result.scalars().all()

    async def list_cities(self) -> Sequence[str]:
        """Return every city with at least one available listing."""
        result = await self.session.execute(
            select(Property.city)
            .where(Property.status == PropertyStatus.AVAILABLE)
            .group_by(Property.city)
            .order_by(Property.city)
        )
        return result.scalars().all()

    async def list_areas(self, city: str | None = None) -> Sequence[str]:
        """Return the neighbourhoods holding available listings.

        Args:
            city: Restrict to one city, matched case-insensitively.

        Returns:
            Neighbourhood names, alphabetically.
        """
        statement = select(Property.area).where(Property.status == PropertyStatus.AVAILABLE)
        if city:
            statement = statement.where(func.lower(Property.city) == city.strip().lower())
        result = await self.session.execute(
            statement.group_by(Property.area).order_by(Property.area)
        )
        return result.scalars().all()

    async def price_range(
        self, *, city: str | None = None, listing_type: ListingType | None = None
    ) -> tuple[Decimal | None, Decimal | None]:
        """Return the cheapest and dearest available listing.

        Args:
            city: Restrict to one city.
            listing_type: Restrict to sale or rent listings.

        Returns:
            The minimum and maximum price, both ``None`` when nothing matches.
        """
        statement = select(func.min(Property.price), func.max(Property.price)).where(
            Property.status == PropertyStatus.AVAILABLE
        )
        if city:
            statement = statement.where(func.lower(Property.city) == city.strip().lower())
        if listing_type is not None:
            statement = statement.where(Property.listing_type == listing_type)
        low, high = (await self.session.execute(statement)).one()
        return low, high

    async def count_by_city(self) -> dict[str, int]:
        """Return how many available listings each city holds."""
        result = await self.session.execute(
            select(Property.city, func.count(Property.id))
            .where(Property.status == PropertyStatus.AVAILABLE)
            .group_by(Property.city)
            .order_by(func.count(Property.id).desc())
        )
        return {city: int(count) for city, count in result.all()}

    def _criteria(
        self,
        *,
        term: str | None,
        city: str | None,
        area: str | None,
        property_types: Sequence[PropertyType] | None,
        listing_type: ListingType | None,
        status: PropertyStatus | None,
        min_price: Decimal | None,
        max_price: Decimal | None,
        min_bedrooms: int | None,
        max_bedrooms: int | None,
        min_bathrooms: int | None,
        min_area_sqft: int | None,
        max_area_sqft: int | None,
    ) -> list[ColumnElement[bool]]:
        """Translate the search arguments into ``WHERE`` clauses.

        Returns:
            The clauses to apply; empty when nothing was constrained.
        """
        clauses: list[ColumnElement[bool]] = []

        if status is not None:
            clauses.append(Property.status == status)
        if city:
            clauses.append(func.lower(Property.city) == city.strip().lower())
        if area:
            clauses.append(Property.area.ilike(f"{_escape_like(area.strip())}%"))
        if property_types:
            clauses.append(Property.property_type.in_(list(property_types)))
        if listing_type is not None:
            clauses.append(Property.listing_type == listing_type)
        if min_price is not None:
            clauses.append(Property.price >= min_price)
        if max_price is not None:
            clauses.append(Property.price <= max_price)
        # A plot has no bedrooms rather than zero of them, so a room filter
        # excludes it instead of treating it as a studio.
        if min_bedrooms is not None:
            clauses.append(Property.bedrooms >= min_bedrooms)
        if max_bedrooms is not None:
            clauses.append(Property.bedrooms <= max_bedrooms)
        if min_bathrooms is not None:
            clauses.append(Property.bathrooms >= min_bathrooms)
        if min_area_sqft is not None:
            clauses.append(Property.area_sqft >= min_area_sqft)
        if max_area_sqft is not None:
            clauses.append(Property.area_sqft <= max_area_sqft)

        if term and term.strip():
            pattern = f"%{_escape_like(term.strip())}%"
            clauses.append(
                or_(*(getattr(Property, field).ilike(pattern) for field in self.searchable_fields))
            )

        return clauses


def _escape_like(value: str) -> str:
    """Escape ``LIKE`` wildcards so user input matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


__all__ = ["PropertyRepository"]
