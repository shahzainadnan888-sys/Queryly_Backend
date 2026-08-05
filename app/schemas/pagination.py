"""Pagination request parameters, metadata and page containers."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from math import ceil
from typing import Self

from pydantic import BaseModel, Field, model_validator

from app.core.constants import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MIN_PAGE_SIZE,
)


class SortOrder(StrEnum):
    """Direction applied to a sort field."""

    ASC = "asc"
    DESC = "desc"


class PaginationParams(BaseModel):
    """Page/size pagination parameters shared by list endpoints."""

    page: int = Field(default=DEFAULT_PAGE, ge=1, description="1-based page number.")
    page_size: int = Field(
        default=DEFAULT_PAGE_SIZE,
        ge=MIN_PAGE_SIZE,
        le=MAX_PAGE_SIZE,
        description="Number of items per page.",
    )
    sort_by: str | None = Field(default=None, description="Field name to sort by.")
    sort_order: SortOrder = Field(default=SortOrder.ASC, description="Sort direction.")

    @property
    def offset(self) -> int:
        """Return the SQL ``OFFSET`` for the requested page."""
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        """Return the SQL ``LIMIT`` for the requested page."""
        return self.page_size


class PageMeta(BaseModel):
    """Pagination metadata attached to the ``meta`` envelope section."""

    page: int = Field(description="Current 1-based page number.")
    page_size: int = Field(description="Number of items per page.")
    total_items: int = Field(description="Total number of matching items.")
    total_pages: int = Field(description="Total number of pages available.")
    has_next: bool = Field(default=False, description="Whether a next page exists.")
    has_previous: bool = Field(default=False, description="Whether a previous page exists.")

    @model_validator(mode="after")
    def _derive_flags(self) -> Self:
        """Derive navigation flags from the page counters."""
        self.has_next = self.page < self.total_pages
        self.has_previous = self.page > 1 and self.total_pages > 0
        return self

    @classmethod
    def create(cls, *, page: int, page_size: int, total_items: int) -> PageMeta:
        """Build page metadata from raw counters.

        Args:
            page: Current 1-based page number.
            page_size: Items per page.
            total_items: Total number of matching items.

        Returns:
            The computed :class:`PageMeta`.
        """
        total_pages = ceil(total_items / page_size) if page_size and total_items else 0
        return cls(
            page=page,
            page_size=page_size,
            total_items=total_items,
            total_pages=total_pages,
        )


class Page[ItemT](BaseModel):
    """A materialised page of items together with its metadata."""

    items: list[ItemT] = Field(default_factory=list, description="Items on the current page.")
    pagination: PageMeta = Field(description="Pagination metadata for this page.")

    @classmethod
    def create(
        cls,
        items: Sequence[ItemT],
        *,
        page: int,
        page_size: int,
        total_items: int,
    ) -> Page[ItemT]:
        """Build a page container from a slice of items.

        Args:
            items: Items belonging to the current page.
            page: Current 1-based page number.
            page_size: Items per page.
            total_items: Total number of matching items.

        Returns:
            The populated :class:`Page`.
        """
        return cls(
            items=list(items),
            pagination=PageMeta.create(page=page, page_size=page_size, total_items=total_items),
        )


__all__ = ["Page", "PageMeta", "PaginationParams", "SortOrder"]
