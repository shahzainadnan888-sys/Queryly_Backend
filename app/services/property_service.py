"""Browsing, searching and seeding the property catalogue."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from app.common.enums import ListingType, PropertyStatus, PropertyType
from app.core.config import Settings
from app.core.exceptions import PropertyNotFoundError
from app.data.properties import property_seeds
from app.models.property import Property
from app.repositories.property_repository import PropertyRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService


class PropertyService(BaseService):
    """Reads over the catalogue, and the one write that seeds it."""

    def __init__(
        self,
        properties: PropertyRepository,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the repository the service reads through.

        Args:
            properties: Catalogue repository.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=properties.session, config=config)
        self.properties = properties

    async def get(self, property_id: uuid.UUID) -> Property:
        """Return one listing.

        Args:
            property_id: Listing to read.

        Returns:
            The listing.

        Raises:
            PropertyNotFoundError: If no listing carries that identifier.
        """
        listing = await self.properties.get(property_id)
        if listing is None:
            raise PropertyNotFoundError()
        return listing

    async def search(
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
        """Return a page of listings matching the given criteria.

        Args:
            params: Validated pagination and sorting parameters.
            term: Free-text term.
            city: Restrict to one city.
            area: Restrict to one neighbourhood, matched as a prefix.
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
        return await self.properties.search_catalogue(
            params,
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

    async def facets(self, *, city: str | None = None) -> dict[str, Any]:
        """Return the values a caller can filter the catalogue by.

        Lets a client build its filter controls from what the catalogue
        actually holds rather than from a hard-coded list that drifts.

        Args:
            city: Narrow the neighbourhood list to one city.

        Returns:
            Cities, areas, property types, listing types and the price range.
        """
        low, high = await self.properties.price_range(city=city)
        return {
            "cities": list(await self.properties.list_cities()),
            "areas": list(await self.properties.list_areas(city)),
            "property_types": [kind.value for kind in PropertyType],
            "listing_types": [kind.value for kind in ListingType],
            "min_price": low,
            "max_price": high,
            "counts_by_city": await self.properties.count_by_city(),
        }

    async def seed_catalogue(self, *, force: bool = False) -> int:
        """Load the mock catalogue into an empty table.

        Idempotent by default: a catalogue that already holds rows is left
        alone, so running this on every boot — which is exactly what a
        development environment wants — does not multiply the listings.

        **Seeded listings carry no photographs.** A generated price for a
        generated address is honest about being generated; a photograph of a
        real building attached to a listing that does not exist is not. Imagery
        arrives by upload against a specific property, so a seeded listing
        answers ``thumbnail: null`` and ``gallery: []`` until one does.

        Args:
            force: Replace the existing catalogue instead of skipping. Deletes
                every listing first, and with them any viewing that references
                one, so it is a development convenience rather than something
                to run against real bookings.

        Returns:
            The number of listings written; zero when the catalogue was
            already populated.
        """
        existing = await self.properties.count()
        if existing and not force:
            self.log.debug("Catalogue already holds {} listings; not seeding", existing)
            return 0

        if force and existing:
            removed = await self.properties.delete_where()
            self.log.warning("Replacing catalogue: {} listings removed", removed)

        rows = [
            {
                "title": seed.title,
                "description": seed.description,
                "city": seed.city,
                "area": seed.area,
                "address": seed.address,
                "property_type": seed.property_type,
                "listing_type": seed.listing_type,
                "status": seed.status,
                "price": seed.price,
                "bedrooms": seed.bedrooms,
                "bathrooms": seed.bathrooms,
                "area_sqft": seed.area_sqft,
                "parking_spaces": seed.parking_spaces,
                "furnished": seed.furnished,
                "latitude": seed.latitude,
                "longitude": seed.longitude,
                "nearby_landmarks": list(seed.nearby_landmarks),
                "amenities": seed.amenities,
                "owner_name": seed.owner_name,
                "owner_phone": seed.owner_phone,
            }
            for seed in property_seeds()
        ]
        await self.properties.bulk_create(rows)
        self.log.info("Seeded {} properties into the catalogue", len(rows))
        return len(rows)


__all__ = ["PropertyService"]
