"""Validation tests for the persistence-facing pydantic schemas."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.common.enums import FavoriteType, MessageRole, SearchType, Theme, UserRole
from app.schemas.business_search import BusinessSearchCreate, BusinessSearchResponse
from app.schemas.conversation import ConversationCreate, ConversationUpdate
from app.schemas.favorite import FavoriteCreate, FavoriteResponse, FavoriteUpdate
from app.schemas.location_cache import LocationCacheCreate
from app.schemas.message import MessageBulkCreate, MessageCreate
from app.schemas.search_history import SearchHistoryCreate
from app.schemas.user import UserCreate, UserInternal, UserResponse, UserUpdate

NOW = datetime.now(UTC)


class TestUserSchemas:
    """Identity input is normalised and constrained."""

    def test_email_is_normalised(self) -> None:
        user = UserCreate(
            email="  Mubashir@Example.COM  ", username="mubashir", password="s3cret!!"
        )

        assert user.email == "mubashir@example.com"

    @pytest.mark.parametrize("email", ["not-an-email", "missing@tld", "@example.com"])
    def test_invalid_emails_are_rejected(self, email: str) -> None:
        with pytest.raises(ValidationError):
            UserCreate(email=email, username="mubashir", password="s3cret!!")

    @pytest.mark.parametrize("username", ["ab", "_leading", "has space", "way" + "x" * 60])
    def test_invalid_usernames_are_rejected(self, username: str) -> None:
        with pytest.raises(ValidationError):
            UserCreate(email="a@example.com", username=username, password="s3cret!!")

    @pytest.mark.parametrize("username", ["abc", "mub.ashir", "mub-ashir", "mub_ashir_99"])
    def test_valid_usernames_are_accepted(self, username: str) -> None:
        assert UserCreate(email="a@example.com", username=username, password="s3cret!!").username

    def test_short_passwords_are_rejected(self) -> None:
        with pytest.raises(ValidationError):
            UserCreate(email="a@example.com", username="mubashir", password="short")

    def test_password_is_not_exposed_in_plain_text(self) -> None:
        user = UserCreate(email="a@example.com", username="mubashir", password="s3cret!!")

        assert "s3cret" not in str(user)
        assert user.password.get_secret_value() == "s3cret!!"

    def test_update_accepts_a_partial_payload(self) -> None:
        update = UserUpdate(full_name="  Mubashir   Gul  ")

        assert update.model_dump(exclude_unset=True) == {"full_name": "Mubashir Gul"}

    def test_response_never_carries_the_digest(self) -> None:
        assert "hashed_password" not in UserResponse.model_fields
        assert "hashed_password" in UserInternal.model_fields

    def test_response_reads_from_an_orm_object(self) -> None:
        from app.models import User

        user = User(
            id=uuid.uuid4(),
            email="a@example.com",
            username="mubashir",
            hashed_password="digest",
            is_active=True,
            is_verified=False,
            # Assigning the derived flag writes through to ``role``.
            is_superuser=False,
            onboarding_completed=False,
            # Column defaults are applied on flush, so a transient instance must
            # carry the non-nullable preferences explicitly.
            timezone="UTC",
            language="en",
            theme=Theme.SYSTEM,
            accent_color="indigo",
            created_at=NOW,
            updated_at=NOW,
        )

        response = UserResponse.model_validate(user)

        assert response.username == "mubashir"
        assert response.display_name == "mubashir"
        assert response.profile_picture_url is None
        assert response.role is UserRole.USER
        assert response.is_superuser is False

    def test_the_superuser_flag_is_derived_from_the_role(self) -> None:
        from app.models import User

        user = User(email="a@example.com", username="mubashir", hashed_password="digest")

        user.role = UserRole.ADMIN
        assert user.is_superuser is True
        assert user.is_staff is True

        user.role = UserRole.SUPPORT_AGENT
        assert user.is_superuser is False
        assert user.is_staff is True

        # Writing the flag writes through to the role, so the two cannot drift.
        user.is_superuser = True
        assert user.role is UserRole.ADMIN


class TestConversationAndMessageSchemas:
    """Chat payloads reject empty content."""

    def test_title_defaults_and_collapses_whitespace(self) -> None:
        created = ConversationCreate(user_id=uuid.uuid4())
        renamed = ConversationUpdate(title="  Nearby   plumbers  ")

        assert created.title == "New conversation"
        assert renamed.title == "Nearby plumbers"

    def test_blank_title_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ConversationUpdate(title="   ")

    def test_message_requires_content(self) -> None:
        with pytest.raises(ValidationError):
            MessageCreate(conversation_id=uuid.uuid4(), role=MessageRole.USER, content="  ")

    def test_negative_token_count_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MessageCreate(
                conversation_id=uuid.uuid4(),
                role=MessageRole.USER,
                content="hi",
                token_count=-1,
            )

    def test_bulk_create_requires_at_least_one_message(self) -> None:
        with pytest.raises(ValidationError):
            MessageBulkCreate(conversation_id=uuid.uuid4(), messages=[])

    def test_unknown_role_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MessageCreate(conversation_id=uuid.uuid4(), role="wizard", content="hi")


class TestSearchHistorySchemas:
    """Coordinates are validated as a pair."""

    def test_coordinates_are_optional(self) -> None:
        entry = SearchHistoryCreate(user_id=uuid.uuid4(), query="plumbers near me")

        assert entry.has_coordinates is False
        assert entry.search_type is SearchType.WEB

    def test_half_a_coordinate_pair_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="together"):
            SearchHistoryCreate(user_id=uuid.uuid4(), query="plumbers", latitude=24.86)

    @pytest.mark.parametrize(("latitude", "longitude"), [(91.0, 0.0), (0.0, 181.0)])
    def test_out_of_range_coordinates_are_rejected(self, latitude: float, longitude: float) -> None:
        with pytest.raises(ValidationError):
            SearchHistoryCreate(
                user_id=uuid.uuid4(), query="plumbers", latitude=latitude, longitude=longitude
            )

    def test_blank_query_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            SearchHistoryCreate(user_id=uuid.uuid4(), query="   ")


class TestFavoriteSchemas:
    """The metadata field bridges the ORM and wire names."""

    def test_metadata_accepts_the_wire_name(self) -> None:
        favorite = FavoriteCreate(
            user_id=uuid.uuid4(),
            title="Ali Plumbing",
            type=FavoriteType.BUSINESS,
            external_id="node/123",
            metadata={"phone": "+92..."},
        )

        assert favorite.item_metadata == {"phone": "+92..."}

    def test_metadata_serialises_under_the_wire_name(self) -> None:
        response = FavoriteResponse(
            id=uuid.uuid4(),
            created_at=NOW,
            updated_at=NOW,
            user_id=uuid.uuid4(),
            title="Ali Plumbing",
            type=FavoriteType.BUSINESS,
            external_id="node/123",
            item_metadata={"rating": 4.5},
        )

        assert response.model_dump(by_alias=True)["metadata"] == {"rating": 4.5}

    def test_metadata_defaults_to_an_empty_object(self) -> None:
        favorite = FavoriteCreate(user_id=uuid.uuid4(), title="X", external_id="node/1")

        assert favorite.item_metadata == {}
        assert favorite.type is FavoriteType.OTHER

    def test_update_leaves_metadata_unset(self) -> None:
        assert FavoriteUpdate(title="X").model_dump(exclude_unset=True) == {"title": "X"}

    def test_blank_external_id_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FavoriteCreate(user_id=uuid.uuid4(), title="X", external_id="   ")


class TestCacheSchemas:
    """Cache payloads normalise providers and bound their lifetime."""

    def test_provider_is_normalised(self) -> None:
        entry = BusinessSearchCreate(query="plumbers", provider="  Overpass ")

        assert entry.provider == "overpass"

    def test_ttl_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            BusinessSearchCreate(query="plumbers", provider="overpass", ttl_seconds=0)

    def test_location_cache_requires_coordinates(self) -> None:
        with pytest.raises(ValidationError):
            LocationCacheCreate(address="Karachi", provider="nominatim")

    def test_location_cache_accepts_a_full_payload(self) -> None:
        entry = LocationCacheCreate(
            address="  Karachi,   Pakistan ",
            provider="nominatim",
            latitude=24.8607,
            longitude=67.0011,
        )

        assert entry.address == "Karachi, Pakistan"

    def test_business_search_response_round_trips(self) -> None:
        response = BusinessSearchResponse(
            id=uuid.uuid4(),
            created_at=NOW,
            updated_at=NOW,
            query="plumbers",
            provider="overpass",
            response_json={"elements": []},
            result_count=0,
            expires_at=NOW,
        )

        assert response.model_dump()["provider"] == "overpass"
