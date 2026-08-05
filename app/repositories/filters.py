"""Declarative query filtering helpers.

Filters are expressed as data (:class:`FilterCondition`) rather than as raw SQL
so that services can compose them, repositories can validate them against an
allow-list, and no caller ever interpolates user input into a statement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, or_
from sqlalchemy.orm import InstrumentedAttribute

from app.core.exceptions import BadRequestError


class FilterOperator(StrEnum):
    """Comparison applied by a :class:`FilterCondition`."""

    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"
    LIKE = "like"
    ILIKE = "ilike"
    CONTAINS = "contains"
    STARTS_WITH = "starts_with"
    ENDS_WITH = "ends_with"
    IN = "in"
    NOT_IN = "not_in"
    IS_NULL = "is_null"
    IS_NOT_NULL = "is_not_null"
    BETWEEN = "between"


@dataclass(frozen=True, slots=True)
class FilterCondition:
    """A single ``WHERE`` clause fragment.

    Attributes:
        field: Name of the model attribute to filter on.
        operator: Comparison to apply.
        value: Right-hand operand; ignored by the null operators, and expected
            to be a two-item sequence for :attr:`FilterOperator.BETWEEN`.
    """

    field: str
    operator: FilterOperator = FilterOperator.EQ
    value: Any = None


def resolve_column(model: Any, field: str) -> InstrumentedAttribute[Any] | None:
    """Return the mapped column named ``field`` on ``model``, if any.

    Args:
        model: ORM model class.
        field: Attribute name to resolve.

    Returns:
        The instrumented attribute, or ``None`` when the model has no such
        mapped column.
    """
    column = getattr(model, field, None)
    return column if isinstance(column, InstrumentedAttribute) else None


def build_clause(model: Any, condition: FilterCondition) -> ColumnElement[bool] | None:
    """Translate a :class:`FilterCondition` into a SQLAlchemy clause.

    Args:
        model: ORM model the condition applies to.
        condition: The condition to translate.

    Returns:
        The clause, or ``None`` when the field is not a mapped column.

    Raises:
        BadRequestError: If the operand does not match the operator, for
            example a ``between`` filter without exactly two bounds.
    """
    column = resolve_column(model, condition.field)
    if column is None:
        return None

    operator = condition.operator
    value = condition.value

    match operator:
        case FilterOperator.EQ:
            return column.is_(None) if value is None else column == value
        case FilterOperator.NE:
            return column.is_not(None) if value is None else column != value
        case FilterOperator.LT:
            return column < value
        case FilterOperator.LTE:
            return column <= value
        case FilterOperator.GT:
            return column > value
        case FilterOperator.GTE:
            return column >= value
        case FilterOperator.LIKE:
            return column.like(f"%{value}%")
        case FilterOperator.ILIKE | FilterOperator.CONTAINS:
            return column.ilike(f"%{_escape_like(str(value))}%")
        case FilterOperator.STARTS_WITH:
            return column.ilike(f"{_escape_like(str(value))}%")
        case FilterOperator.ENDS_WITH:
            return column.ilike(f"%{_escape_like(str(value))}")
        case FilterOperator.IN | FilterOperator.NOT_IN:
            if not isinstance(value, Sequence) or isinstance(value, str | bytes):
                raise BadRequestError(f"Filter '{condition.field}' requires a sequence of values.")
            values = list(value)
            return column.in_(values) if operator is FilterOperator.IN else column.not_in(values)
        case FilterOperator.IS_NULL:
            return column.is_(None)
        case FilterOperator.IS_NOT_NULL:
            return column.is_not(None)
        case FilterOperator.BETWEEN:
            if not isinstance(value, Sequence) or len(value) != 2:
                raise BadRequestError(
                    f"Filter '{condition.field}' requires exactly two bounds for 'between'."
                )
            return column.between(value[0], value[1])

    return None


def normalize_filters(
    filters: Mapping[str, Any] | Sequence[FilterCondition] | None,
) -> tuple[FilterCondition, ...]:
    """Coerce the accepted filter shapes into a tuple of conditions.

    A mapping is interpreted as equality filters, which keeps the common case
    (``{"user_id": user_id}``) concise.

    Args:
        filters: Mapping of field to value, an explicit condition sequence, or
            ``None``.

    Returns:
        The normalised conditions.
    """
    if not filters:
        return ()
    if isinstance(filters, Mapping):
        return tuple(FilterCondition(field=key, value=value) for key, value in filters.items())
    return tuple(filters)


def apply_filters(
    statement: Select[Any],
    model: Any,
    filters: Mapping[str, Any] | Sequence[FilterCondition] | None,
    *,
    allowed: set[str] | None = None,
) -> Select[Any]:
    """Apply every valid condition in ``filters`` to ``statement``.

    Conditions naming an unmapped column are ignored; conditions naming a
    column excluded by ``allowed`` are rejected, because silently dropping an
    explicitly restricted filter could widen a result set unexpectedly.

    Args:
        statement: Statement to narrow.
        model: ORM model the statement selects from.
        filters: Filters to apply.
        allowed: Optional allow-list of filterable field names.

    Returns:
        The filtered statement.

    Raises:
        BadRequestError: If a condition targets a field outside ``allowed``.
    """
    clauses: list[ColumnElement[bool]] = []
    for condition in normalize_filters(filters):
        if allowed is not None and condition.field not in allowed:
            raise BadRequestError(f"Filtering on '{condition.field}' is not supported.")
        clause = build_clause(model, condition)
        if clause is not None:
            clauses.append(clause)

    return statement.where(and_(*clauses)) if clauses else statement


def build_search_clause(model: Any, term: str, fields: Sequence[str]) -> ColumnElement[bool] | None:
    """Build a case-insensitive ``OR`` search clause across ``fields``.

    Args:
        model: ORM model to search.
        term: Raw search term supplied by the caller.
        fields: Names of the text columns to match against.

    Returns:
        The combined clause, or ``None`` when the term is blank or no field is
        searchable.
    """
    pattern = f"%{_escape_like(term.strip())}%"
    if not term.strip():
        return None

    clauses = [
        column.ilike(pattern)
        for field in fields
        if (column := resolve_column(model, field)) is not None
    ]
    if not clauses:
        return None
    return or_(*clauses)


def _escape_like(value: str) -> str:
    """Escape ``LIKE`` wildcards so user input matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


__all__ = [
    "FilterCondition",
    "FilterOperator",
    "apply_filters",
    "build_clause",
    "build_search_clause",
    "normalize_filters",
    "resolve_column",
]
