"""Tests for the declarative filtering helpers and repository query building."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.exceptions import BadRequestError
from app.models import Favorite, SearchHistory, User
from app.repositories.filters import (
    FilterCondition,
    FilterOperator,
    apply_filters,
    build_clause,
    build_search_clause,
    normalize_filters,
    resolve_column,
)


def compile_sql(statement: object) -> str:
    """Render a statement or clause as PostgreSQL SQL with inline literals."""
    return str(
        statement.compile(  # type: ignore[union-attr]
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


class TestColumnResolution:
    """Only mapped columns are addressable by name."""

    def test_mapped_column_resolves(self) -> None:
        assert resolve_column(User, "email") is not None

    def test_unmapped_attribute_returns_none(self) -> None:
        assert resolve_column(User, "to_dict") is None
        assert resolve_column(User, "does_not_exist") is None


class TestNormalizeFilters:
    """Both accepted filter shapes converge on the same representation."""

    def test_mapping_becomes_equality_conditions(self) -> None:
        conditions = normalize_filters({"is_active": True})

        assert conditions == (FilterCondition("is_active", FilterOperator.EQ, True),)

    def test_sequence_is_passed_through(self) -> None:
        condition = FilterCondition("email", FilterOperator.ILIKE, "a")

        assert normalize_filters([condition]) == (condition,)

    def test_empty_filters(self) -> None:
        assert normalize_filters(None) == ()
        assert normalize_filters({}) == ()


class TestBuildClause:
    """Every operator renders the SQL it claims to."""

    @pytest.mark.parametrize(
        ("operator", "value", "expected"),
        [
            (FilterOperator.EQ, "a@b.co", "users.email = 'a@b.co'"),
            (FilterOperator.NE, "a@b.co", "users.email != 'a@b.co'"),
            (FilterOperator.IN, ["a@b.co"], "users.email IN ('a@b.co')"),
            (FilterOperator.IS_NULL, None, "users.email IS NULL"),
            (FilterOperator.IS_NOT_NULL, None, "users.email IS NOT NULL"),
        ],
    )
    def test_operators(self, operator: FilterOperator, value: object, expected: str) -> None:
        clause = build_clause(User, FilterCondition("email", operator, value))

        assert expected in compile_sql(clause)

    def test_equality_with_none_becomes_is_null(self) -> None:
        clause = build_clause(User, FilterCondition("last_login", FilterOperator.EQ, None))

        assert "IS NULL" in compile_sql(clause)

    def test_between_renders_both_bounds(self) -> None:
        clause = build_clause(
            SearchHistory, FilterCondition("latitude", FilterOperator.BETWEEN, (10.0, 20.0))
        )

        assert "BETWEEN 10.0 AND 20.0" in compile_sql(clause)

    def test_between_rejects_wrong_arity(self) -> None:
        with pytest.raises(BadRequestError, match="two bounds"):
            build_clause(SearchHistory, FilterCondition("latitude", FilterOperator.BETWEEN, (1.0,)))

    def test_in_rejects_a_bare_string(self) -> None:
        with pytest.raises(BadRequestError, match="sequence of values"):
            build_clause(User, FilterCondition("email", FilterOperator.IN, "a@b.co"))

    def test_unknown_field_yields_no_clause(self) -> None:
        assert build_clause(User, FilterCondition("nope", FilterOperator.EQ, 1)) is None

    def test_like_wildcards_in_user_input_are_escaped(self) -> None:
        clause = build_clause(User, FilterCondition("email", FilterOperator.CONTAINS, "100%_off"))

        assert clause.right.value == "%100\\%\\_off%"

    @pytest.mark.parametrize(
        ("operator", "expected"),
        [
            (FilterOperator.CONTAINS, "%mub%"),
            (FilterOperator.STARTS_WITH, "mub%"),
            (FilterOperator.ENDS_WITH, "%mub"),
        ],
    )
    def test_pattern_anchoring(self, operator: FilterOperator, expected: str) -> None:
        clause = build_clause(User, FilterCondition("username", operator, "mub"))

        assert clause.right.value == expected


class TestApplyFilters:
    """Filters narrow a statement and respect the allow-list."""

    def test_conditions_are_combined(self) -> None:
        statement = apply_filters(select(User), User, {"is_active": True, "is_verified": True})
        sql = compile_sql(statement)

        assert "users.is_active = true" in sql
        assert "users.is_verified = true" in sql

    def test_unknown_field_is_ignored(self) -> None:
        statement = apply_filters(select(User), User, {"unknown_column": 1})

        assert "WHERE" not in compile_sql(statement)

    def test_disallowed_field_is_rejected(self) -> None:
        with pytest.raises(BadRequestError, match="not supported"):
            apply_filters(select(User), User, {"email": "a@b.co"}, allowed={"username"})

    def test_no_filters_leaves_the_statement_untouched(self) -> None:
        assert compile_sql(apply_filters(select(User), User, None)) == compile_sql(select(User))


class TestSearchClause:
    """Free-text search spans the configured columns."""

    def test_search_spans_every_field(self) -> None:
        clause = build_search_clause(User, "mub", ["email", "username"])

        assert [str(part.left) for part in clause.clauses] == ["users.email", "users.username"]
        assert {part.right.value for part in clause.clauses} == {"%mub%"}
        assert " OR " in compile_sql(clause)

    def test_blank_term_produces_no_clause(self) -> None:
        assert build_search_clause(User, "   ", ["email"]) is None

    def test_unknown_fields_produce_no_clause(self) -> None:
        assert build_search_clause(User, "mub", ["nope"]) is None


class TestRepositoryQueryBuilding:
    """The repository composes filters, ordering and pagination correctly."""

    def test_default_ordering_is_newest_first(self) -> None:
        from app.repositories.user_repository import UserRepository

        repository = UserRepository.__new__(UserRepository)
        repository.model = User
        statement = repository._ordered(select(User), None)

        assert "ORDER BY users.created_at DESC" in compile_sql(statement)

    def test_messages_read_oldest_first(self) -> None:
        from app.models import Message
        from app.repositories.message_repository import MessageRepository

        repository = MessageRepository.__new__(MessageRepository)
        repository.model = Message
        statement = repository._ordered(select(Message), None)

        assert "ORDER BY messages.created_at ASC" in compile_sql(statement)

    def test_filterable_allow_list_is_enforced(self) -> None:
        from app.repositories.favorite_repository import FavoriteRepository

        repository = FavoriteRepository.__new__(FavoriteRepository)
        repository.model = Favorite

        with pytest.raises(BadRequestError):
            repository._filtered({"item_metadata": {}})

    def test_ownership_filter_reaches_the_where_clause(self) -> None:
        from app.repositories.favorite_repository import FavoriteRepository

        repository = FavoriteRepository.__new__(FavoriteRepository)
        repository.model = Favorite
        user_id = uuid.uuid4()

        assert str(user_id) in compile_sql(repository._filtered({"user_id": user_id}))
