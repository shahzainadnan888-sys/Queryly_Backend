"""Schemas for the favourites aggregate.

The ORM attribute is ``item_metadata`` — ``metadata`` is reserved by
SQLAlchemy — while the wire format keeps the ``metadata`` name, so the field
declares an alias in both directions.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import AliasChoices, Field

from app.common.enums import FavoriteType
from app.schemas.common import BaseSchema, EntitySchema
from app.schemas.fields import ExternalId, FavoriteTitle

_METADATA_ALIASES = AliasChoices("item_metadata", "metadata")


class FavoriteBase(BaseSchema):
    """Fields shared by the favourite input schemas."""

    title: FavoriteTitle
    type: FavoriteType = Field(
        default=FavoriteType.OTHER, description="Category of the bookmarked entity."
    )
    external_id: ExternalId
    item_metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=_METADATA_ALIASES,
        serialization_alias="metadata",
        description="Provider payload kept alongside the bookmark.",
    )


class FavoriteCreate(FavoriteBase):
    """Payload accepted when bookmarking an entity."""

    user_id: UUID = Field(description="Owner of the favourite.")


class FavoriteCreateInternal(FavoriteCreate):
    """Repository-facing creation payload."""


class FavoriteUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    title: FavoriteTitle | None = None
    item_metadata: dict[str, Any] | None = Field(
        default=None,
        validation_alias=_METADATA_ALIASES,
        serialization_alias="metadata",
        description="Provider payload kept alongside the bookmark.",
    )


class FavoriteResponse(EntitySchema):
    """Public representation of a bookmark."""

    user_id: UUID = Field(description="Owner of the favourite.")
    title: str = Field(description="Display title of the bookmarked entity.")
    type: FavoriteType = Field(description="Category of the bookmarked entity.")
    external_id: str = Field(description="Identifier of the entity in the upstream provider.")
    item_metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=_METADATA_ALIASES,
        serialization_alias="metadata",
        description="Provider payload kept alongside the bookmark.",
    )


class FavoriteInternal(FavoriteResponse):
    """Full row representation used between layers."""


class AddFavoriteRequest(FavoriteBase):
    """Payload sent by a user bookmarking something.

    The owner is taken from the access token rather than the body, so a caller
    cannot bookmark on someone else's behalf.
    """

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "examples": [
                {
                    "title": "Ali Plumbing",
                    "type": "business",
                    "external_id": "node/5121933044",
                    "metadata": {
                        "latitude": 24.862,
                        "longitude": 67.002,
                        "phone": "+92 300 1234567",
                    },
                },
                {
                    "title": "Current Bitcoin price",
                    "type": "search",
                    "external_id": "current-bitcoin-price",
                },
            ]
        }
    }


class UpdateFavoriteRequest(FavoriteUpdate):
    """Partial update of a bookmark's title or stored payload."""


class FavoriteCategoryCount(BaseSchema):
    """How many bookmarks a user holds in one category."""

    type: FavoriteType = Field(description="Category of the bookmarked entity.")
    label: str = Field(description="Human-readable category name.")
    count: int = Field(ge=0, description="Bookmarks held in this category.")


class FavoriteStats(BaseSchema):
    """A user's bookmarking activity, summarised."""

    total: int = Field(ge=0, description="Bookmarks held in total.")
    categories: list[FavoriteCategoryCount] = Field(
        default_factory=list, description="Counts per category, largest first."
    )


class FavoriteDeletionResult(BaseSchema):
    """How many bookmarks a bulk delete removed."""

    deleted: int = Field(ge=0, description="Bookmarks removed.")


__all__ = [
    "AddFavoriteRequest",
    "FavoriteBase",
    "FavoriteCategoryCount",
    "FavoriteCreate",
    "FavoriteCreateInternal",
    "FavoriteDeletionResult",
    "FavoriteInternal",
    "FavoriteResponse",
    "FavoriteStats",
    "FavoriteUpdate",
    "UpdateFavoriteRequest",
]
