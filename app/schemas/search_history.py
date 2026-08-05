"""Schemas for the search-history aggregate."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field

from app.common.enums import SearchType
from app.schemas.common import BaseSchema, CoordinatesSchema, EntitySchema
from app.schemas.fields import SearchQuery


class SearchHistoryBase(CoordinatesSchema):
    """Fields shared by the search-history input schemas."""

    query: SearchQuery
    search_type: SearchType = Field(
        default=SearchType.WEB, description="Category of search that was performed."
    )


class SearchHistoryCreate(SearchHistoryBase):
    """Payload accepted when recording a search."""

    user_id: UUID = Field(description="User who issued the query.")


class SearchHistoryCreateInternal(SearchHistoryCreate):
    """Repository-facing creation payload."""


class SearchHistoryUpdate(BaseSchema):
    """Partial update payload; omitted fields are left untouched."""

    query: SearchQuery | None = None
    search_type: SearchType | None = None


class SearchHistoryResponse(EntitySchema):
    """Public representation of a history entry."""

    user_id: UUID = Field(description="User who issued the query.")
    query: str = Field(description="Raw query text as typed by the user.")
    search_type: SearchType = Field(description="Category of search that was performed.")
    latitude: float | None = Field(default=None, description="Latitude in decimal degrees.")
    longitude: float | None = Field(default=None, description="Longitude in decimal degrees.")


class SearchHistoryInternal(SearchHistoryResponse):
    """Full row representation used between layers."""


class SearchHistoryStats(BaseSchema):
    """Aggregated view of a user's search activity."""

    total: int = Field(ge=0, description="Total number of recorded searches.")
    by_type: dict[SearchType, int] = Field(
        default_factory=dict, description="Search count per category."
    )
    top_queries: list[str] = Field(
        default_factory=list, description="Most frequently issued queries."
    )


__all__ = [
    "SearchHistoryBase",
    "SearchHistoryCreate",
    "SearchHistoryCreateInternal",
    "SearchHistoryInternal",
    "SearchHistoryResponse",
    "SearchHistoryStats",
    "SearchHistoryUpdate",
]
