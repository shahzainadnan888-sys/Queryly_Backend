"""Pagination arithmetic and SQLAlchemy helpers."""

from __future__ import annotations

from collections.abc import Sequence
from math import ceil
from typing import Any

from sqlalchemy import Select, func, select

from app.core.constants import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, MIN_PAGE_SIZE
from app.schemas.pagination import Page, PageMeta, PaginationParams, SortOrder


def normalize_page(page: int | None) -> int:
    """Clamp a page number to a valid 1-based value."""
    return max(DEFAULT_PAGE, page or DEFAULT_PAGE)


def normalize_page_size(page_size: int | None) -> int:
    """Clamp a page size to the configured bounds."""
    size = page_size or DEFAULT_PAGE_SIZE
    return max(MIN_PAGE_SIZE, min(size, MAX_PAGE_SIZE))


def calculate_offset(page: int, page_size: int) -> int:
    """Return the SQL ``OFFSET`` for a page/size pair."""
    return (normalize_page(page) - 1) * normalize_page_size(page_size)


def calculate_total_pages(total_items: int, page_size: int) -> int:
    """Return the number of pages needed to cover ``total_items``."""
    size = normalize_page_size(page_size)
    return ceil(total_items / size) if total_items > 0 else 0


def build_page_meta(*, page: int, page_size: int, total_items: int) -> PageMeta:
    """Return pagination metadata for the given counters."""
    return PageMeta.create(
        page=normalize_page(page),
        page_size=normalize_page_size(page_size),
        total_items=max(total_items, 0),
    )


def paginate_sequence[T](items: Sequence[T], *, page: int, page_size: int) -> Page[T]:
    """Paginate an in-memory sequence.

    Args:
        items: Full collection to slice.
        page: Requested 1-based page number.
        page_size: Requested page size.

    Returns:
        A :class:`~app.schemas.pagination.Page` holding the requested slice.
    """
    current_page = normalize_page(page)
    size = normalize_page_size(page_size)
    offset = (current_page - 1) * size
    return Page.create(
        items[offset : offset + size],
        page=current_page,
        page_size=size,
        total_items=len(items),
    )


def apply_pagination(statement: Select[Any], params: PaginationParams) -> Select[Any]:
    """Apply ``LIMIT``/``OFFSET`` from ``params`` to a select statement.

    Args:
        statement: Statement to paginate.
        params: Validated pagination parameters.

    Returns:
        The paginated statement.
    """
    return statement.limit(params.limit).offset(params.offset)


def apply_sorting(
    statement: Select[Any], params: PaginationParams, *, model: Any, allowed: set[str] | None = None
) -> Select[Any]:
    """Apply ``ORDER BY`` from ``params`` when the sort field is permitted.

    Unknown or disallowed sort fields are ignored rather than rejected, keeping
    list endpoints resilient to client typos.

    Args:
        statement: Statement to sort.
        params: Validated pagination parameters.
        model: ORM model whose columns may be sorted on.
        allowed: Optional allow-list of sortable column names.

    Returns:
        The sorted statement.
    """
    field = params.sort_by
    if not field:
        return statement
    if allowed is not None and field not in allowed:
        return statement

    column = getattr(model, field, None)
    if column is None:
        return statement
    descending = params.sort_order is SortOrder.DESC
    return statement.order_by(column.desc() if descending else column.asc())


def count_statement(statement: Select[Any]) -> Select[Any]:
    """Return a ``COUNT(*)`` statement derived from ``statement``.

    Args:
        statement: The statement whose matching rows should be counted.

    Returns:
        A statement selecting the total row count.
    """
    return select(func.count()).select_from(statement.order_by(None).subquery())


__all__ = [
    "apply_pagination",
    "apply_sorting",
    "build_page_meta",
    "calculate_offset",
    "calculate_total_pages",
    "count_statement",
    "normalize_page",
    "normalize_page_size",
    "paginate_sequence",
]
