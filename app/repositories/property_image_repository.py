"""Data access for property photographs."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import ClassVar

from sqlalchemy import func, select, update

from app.models.property_image import PropertyImage
from app.repositories.base import BaseRepository


class PropertyImageRepository(BaseRepository[PropertyImage]):
    """Queries over the photographs belonging to a listing.

    Every read is scoped by ``property_id``. An image is addressed *through*
    its property rather than on its own, so a caller holding one listing's
    identifier cannot reach another listing's media by guessing an image id.
    """

    model = PropertyImage
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "sort_order"}
    filterable_fields: ClassVar[set[str] | None] = {"id", "property_id", "is_primary"}
    default_order_by: ClassVar[str] = "sort_order"

    async def list_for_property(self, property_id: uuid.UUID) -> Sequence[PropertyImage]:
        """Return one listing's photographs in display order.

        Args:
            property_id: Listing whose photographs to read.

        Returns:
            The primary image first, then the gallery by ``sort_order``.
        """
        result = await self.session.execute(
            select(PropertyImage)
            .where(PropertyImage.property_id == property_id)
            .order_by(
                PropertyImage.is_primary.desc(),
                PropertyImage.sort_order.asc(),
                PropertyImage.created_at.asc(),
                PropertyImage.id.asc(),
            )
        )
        return result.scalars().all()

    async def get_for_property(
        self, image_id: uuid.UUID, property_id: uuid.UUID
    ) -> PropertyImage | None:
        """Return one photograph, but only if it belongs to that listing.

        Args:
            image_id: Photograph to read.
            property_id: Listing it must belong to.

        Returns:
            The photograph, or ``None`` when it does not exist or is filed
            under a different listing.
        """
        result = await self.session.execute(
            select(PropertyImage).where(
                PropertyImage.id == image_id,
                PropertyImage.property_id == property_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_primary(self, property_id: uuid.UUID) -> PropertyImage | None:
        """Return a listing's lead photograph, when it has one."""
        result = await self.session.execute(
            select(PropertyImage).where(
                PropertyImage.property_id == property_id,
                PropertyImage.is_primary.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def count_for_property(self, property_id: uuid.UUID) -> int:
        """Return how many photographs a listing holds."""
        result = await self.session.execute(
            select(func.count(PropertyImage.id)).where(PropertyImage.property_id == property_id)
        )
        return int(result.scalar_one())

    async def next_sort_order(self, property_id: uuid.UUID) -> int:
        """Return the position a newly added gallery image should take.

        Args:
            property_id: Listing the image is being added to.

        Returns:
            One past the highest position in use, or zero for the first image.
        """
        result = await self.session.execute(
            select(func.max(PropertyImage.sort_order)).where(
                PropertyImage.property_id == property_id
            )
        )
        highest = result.scalar_one()
        return 0 if highest is None else int(highest) + 1

    async def clear_primary(
        self, property_id: uuid.UUID, *, except_id: uuid.UUID | None = None
    ) -> int:
        """Demote whichever photograph currently leads the listing.

        Run before promoting another, because the partial unique index allows
        only one primary per listing and would otherwise reject the promotion.

        Args:
            property_id: Listing to demote the lead image on.
            except_id: Photograph to leave alone.

        Returns:
            How many rows were demoted.
        """
        statement = (
            update(PropertyImage)
            .where(
                PropertyImage.property_id == property_id,
                PropertyImage.is_primary.is_(True),
            )
            .values(is_primary=False)
        )
        if except_id is not None:
            statement = statement.where(PropertyImage.id != except_id)

        result = await self.session.execute(
            statement.execution_options(synchronize_session="fetch")
        )
        await self.session.flush()
        return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["PropertyImageRepository"]
