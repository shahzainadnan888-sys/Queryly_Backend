"""Structural tests over the ORM metadata.

These assertions pin the schema contract — table names, indexes, constraints
and cascade behaviour — without needing a database connection.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Table
from sqlalchemy.orm import class_mapper

from app.common.enums import UserRole
from app.models import (
    Base,
    BusinessSearch,
    Conversation,
    Favorite,
    LocationCache,
    Message,
    SearchHistory,
    User,
)

ALL_MODELS = [
    User,
    Conversation,
    Message,
    SearchHistory,
    Favorite,
    BusinessSearch,
    LocationCache,
]


def index_names(table: Table) -> set[str]:
    """Return the names of every index declared on ``table``."""
    return {index.name for index in table.indexes if index.name}


def constraint_names(table: Table) -> set[str]:
    """Return the names of every constraint declared on ``table``."""
    return {constraint.name for constraint in table.constraints if constraint.name}


class TestSchemaShape:
    """Every model shares the same identity and audit contract."""

    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    def test_uuid_primary_key(self, model: type[Base]) -> None:
        primary_key = list(model.__table__.primary_key.columns)

        assert len(primary_key) == 1
        assert primary_key[0].name == "id"
        assert primary_key[0].type.python_type.__name__ == "UUID"

    @pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.__name__)
    def test_timestamp_columns_are_timezone_aware(self, model: type[Base]) -> None:
        for column_name in ("created_at", "updated_at"):
            column = model.__table__.columns[column_name]
            assert column.nullable is False
            assert column.type.timezone is True

    def test_table_names(self) -> None:
        assert {model.__tablename__ for model in ALL_MODELS} == {
            "users",
            "conversations",
            "messages",
            "search_history",
            "favorites",
            "business_search_cache",
            "location_cache",
        }

    def test_every_table_is_registered_in_metadata(self) -> None:
        assert {model.__tablename__ for model in ALL_MODELS} <= set(Base.metadata.tables)


class TestUserModel:
    """Identity columns are unique and indexed."""

    def test_email_and_username_are_unique(self) -> None:
        assert User.__table__.columns["email"].unique is True
        assert User.__table__.columns["username"].unique is True

    def test_identity_columns_are_indexed(self) -> None:
        assert {"ix_users_email", "ix_users_username", "ix_users_created_at"} <= index_names(
            User.__table__
        )

    def test_flag_defaults(self) -> None:
        columns = User.__table__.columns
        assert columns["is_active"].default.arg is True
        assert columns["is_verified"].default.arg is False
        assert columns["onboarding_completed"].default.arg is False
        assert columns["role"].default.arg is UserRole.USER

    def test_privilege_is_a_role_not_a_column(self) -> None:
        # ``is_superuser`` is derived from ``role`` so the two cannot disagree.
        # Storing both would let a migration or a stray write desynchronise them.
        assert "is_superuser" not in User.__table__.columns
        assert "role" in User.__table__.columns

    def test_check_constraints(self) -> None:
        assert {"ck_users_email_format", "ck_users_username_length"} <= constraint_names(
            User.__table__
        )


class TestRelationships:
    """Ownership cascades from users down to messages."""

    @pytest.mark.parametrize(
        ("model", "column", "target"),
        [
            (Conversation, "user_id", "users.id"),
            (SearchHistory, "user_id", "users.id"),
            (Favorite, "user_id", "users.id"),
            (Message, "conversation_id", "conversations.id"),
        ],
        ids=["conversation", "search_history", "favorite", "message"],
    )
    def test_foreign_keys_cascade_on_delete(
        self, model: type[Base], column: str, target: str
    ) -> None:
        foreign_key = next(iter(model.__table__.columns[column].foreign_keys))

        assert str(foreign_key.column) == target
        assert foreign_key.ondelete == "CASCADE"

    @pytest.mark.parametrize(
        ("model", "relationship_name"),
        [
            (User, "conversations"),
            (User, "search_history"),
            (User, "favorites"),
            (Conversation, "messages"),
        ],
        ids=[
            "user.conversations",
            "user.search_history",
            "user.favorites",
            "conversation.messages",
        ],
    )
    def test_orm_relationships_delete_orphans(
        self, model: type[Base], relationship_name: str
    ) -> None:
        relationship = class_mapper(model).relationships[relationship_name]

        assert relationship.cascade.delete_orphan is True
        assert relationship.passive_deletes is True

    def test_messages_are_ordered_chronologically(self) -> None:
        relationship = class_mapper(Conversation).relationships["messages"]

        assert [str(clause) for clause in relationship.order_by] == ["messages.created_at"]

    def test_back_populates_are_symmetric(self) -> None:
        assert class_mapper(Conversation).relationships["user"].back_populates == "conversations"
        assert class_mapper(Message).relationships["conversation"].back_populates == "messages"


class TestIndexes:
    """Query paths declared by the repositories are backed by indexes."""

    def test_conversation_listing_indexes(self) -> None:
        assert {
            "ix_conversations_user_id_created_at",
            "ix_conversations_user_id_updated_at",
            "ix_conversations_created_at",
        } <= index_names(Conversation.__table__)

    def test_message_transcript_indexes(self) -> None:
        assert {
            "ix_messages_conversation_id_created_at",
            "ix_messages_created_at",
        } <= index_names(Message.__table__)

    def test_search_history_indexes(self) -> None:
        assert {
            "ix_search_history_user_id_created_at",
            "ix_search_history_query",
            "ix_search_history_coordinates",
        } <= index_names(SearchHistory.__table__)

    @pytest.mark.parametrize(
        "model", [BusinessSearch, LocationCache], ids=["business_search", "location_cache"]
    )
    def test_cache_tables_index_key_and_expiry(self, model: type[Base]) -> None:
        columns = model.__table__.columns

        assert columns["cache_key"].unique is True
        assert columns["cache_key"].index is True
        assert columns["expires_at"].index is True

    def test_favorite_metadata_uses_a_gin_index(self) -> None:
        index = next(
            index for index in Favorite.__table__.indexes if index.name == "ix_favorites_metadata"
        )

        assert index.dialect_options["postgresql"]["using"] == "gin"


class TestConstraints:
    """Domain rules are enforced by the database, not only by the schemas."""

    def test_favorites_are_unique_per_user_and_entity(self) -> None:
        assert "uq_favorites_user_type_external" in constraint_names(Favorite.__table__)

    @pytest.mark.parametrize(
        "model", [SearchHistory, BusinessSearch], ids=["search_history", "business_search"]
    )
    def test_optional_coordinates_must_be_paired(self, model: type[Base]) -> None:
        names = constraint_names(model.__table__)
        table = model.__tablename__

        assert f"ck_{table}_coordinates_paired" in names
        assert f"ck_{table}_latitude_range" in names
        assert f"ck_{table}_longitude_range" in names

    def test_location_cache_requires_coordinates(self) -> None:
        columns = LocationCache.__table__.columns

        assert columns["latitude"].nullable is False
        assert columns["longitude"].nullable is False
        assert "ck_location_cache_coordinates_paired" not in constraint_names(
            LocationCache.__table__
        )

    def test_token_count_cannot_be_negative(self) -> None:
        assert "ck_messages_token_count_non_negative" in constraint_names(Message.__table__)


class TestColumnNaming:
    """The favourites payload keeps its wire name in the database."""

    def test_metadata_column_is_named_metadata(self) -> None:
        assert "metadata" in Favorite.__table__.columns
        assert Favorite.item_metadata.property.columns[0].name == "metadata"
