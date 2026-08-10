"""End-to-end tests for the user management endpoints.

These exercise the real stack — routes, dependencies, services, repositories,
PostgreSQL and Redis — so they are skipped unless ``QUERYLY_DB_TESTS=1`` is
set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_users_api.py

Rows are rolled back, uploaded files land in a per-test temporary directory,
and the Redis keys written along the way are removed afterwards.
"""

from __future__ import annotations

import os
import struct
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import close_database, db_manager, get_db_session, init_database
from app.core.dependencies import get_file_storage
from app.core.redis import close_redis, init_redis, redis_manager
from app.core.storage import LocalFileStorage
from app.repositories.user_repository import UserRepository
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the user management integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
USERS = "/api/v1/users"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 12 + b"payload"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 12 + b"payload"
GIF = b"GIF89a" + b"\x00" * 20
WEBP = b"RIFF" + struct.pack("<I", 32) + b"WEBP" + b"VP8 " + b"\x00" * 8


@pytest_asyncio.fixture(scope="session")
async def infrastructure() -> AsyncIterator[None]:
    """Open the database and cache connections for the whole session."""
    await init_database()
    await init_redis()
    yield
    await close_redis()
    await close_database()


@pytest_asyncio.fixture
async def session(infrastructure: None) -> AsyncIterator[AsyncSession]:
    """Yield a session whose writes are rolled back when the test ends."""
    async with db_manager.engine.connect() as connection:
        transaction = await connection.begin()
        db_session = AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        try:
            yield db_session
        finally:
            await db_session.close()
            await transaction.rollback()


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    """Return storage rooted in a throwaway directory."""
    config = get_settings().model_copy(update={"MEDIA_ROOT": tmp_path})
    return LocalFileStorage(config)


@pytest_asyncio.fixture
async def client(session: AsyncSession, storage: LocalFileStorage) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session and temporary storage."""
    from app.main import create_application

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_file_storage] = lambda: storage

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the auth keys a test wrote to Redis."""
    yield
    settings: Settings = get_settings()
    cache = redis_manager.client
    for namespace in ("auth:revoked", "auth:reset"):
        keys = [key async for key in cache.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await cache.delete(*keys)


def credentials(**overrides: Any) -> dict[str, Any]:
    """Build a unique registration payload."""
    suffix = uuid.uuid4().hex[:12]
    return {
        "email": f"{suffix}@queryly-test.dev",
        "username": f"user_{suffix}",
        "password": PASSWORD,
        "full_name": "Test Account",
    } | overrides


async def register(client: AsyncClient, **overrides: Any) -> dict[str, Any]:
    """Register an account and return the decoded envelope data."""
    response = await client.post(f"{AUTH}/register", json=credentials(**overrides))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def bearer(access_token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {access_token}"}


async def make_superuser(session: AsyncSession, user_id: str) -> None:
    """Grant platform privileges to an account."""
    repository = UserRepository(session)
    user = await repository.get(uuid.UUID(user_id))
    await repository.update(user, is_superuser=True)


class TestProfileRetrieval:
    """`/users/me` returns the caller's own profile and nothing else."""

    async def test_it_returns_the_full_profile(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{USERS}/me", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["id"] == account["user"]["id"]
        assert data["email"] == account["user"]["email"]
        assert data["timezone"] == "UTC"
        assert data["language"] == "en"
        assert data["profile_picture_url"] is None

    async def test_the_digest_is_never_returned(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{USERS}/me", headers=bearer(account["access_token"]))

        assert "hashed_password" not in response.text
        assert "argon2" not in response.text

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.get(f"{USERS}/me")

        assert response.status_code == 401
        assert assert_envelope(response.json(), success=False)["meta"]["error"]["code"]

    async def test_account_information_is_returned(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{USERS}/me/account", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["is_deleted"] is False
        assert data["has_profile_picture"] is False
        assert "bio" not in data


class TestProfileUpdate:
    """Partial updates touch only what the body carries."""

    async def test_profile_fields_are_updated(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.patch(
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={
                "first_name": "  Mubashir  ",
                "last_name": "Gul",
                "bio": "Building Queryly.",
                "country": "pk",
                "city": "Karachi",
                "timezone": "Asia/Karachi",
                "language": "EN",
            },
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["first_name"] == "Mubashir"
        assert data["display_name"] == "Mubashir Gul"
        assert data["country"] == "PK"
        assert data["language"] == "en"
        assert data["timezone"] == "Asia/Karachi"

    async def test_omitted_fields_are_left_alone(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.patch(
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"first_name": "Mubashir", "city": "Karachi"},
        )

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={"city": "Lahore"}
        )

        data = response.json()["data"]
        assert data["city"] == "Lahore"
        assert data["first_name"] == "Mubashir"

    async def test_an_explicit_null_clears_a_field(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={"bio": "Something"}
        )

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={"bio": None}
        )

        assert response.json()["data"]["bio"] is None

    async def test_the_username_can_be_changed(self, client: AsyncClient) -> None:
        account = await register(client)
        new_username = f"renamed_{uuid.uuid4().hex[:8]}"

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={"username": new_username}
        )

        assert response.status_code == 200
        assert response.json()["data"]["username"] == new_username

    async def test_the_email_can_be_changed_and_resets_verification(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))
        await repository.set_verified(user, verified=True)
        new_email = f"{uuid.uuid4().hex[:10]}@queryly-test.dev"

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={"email": new_email}
        )

        data = response.json()["data"]
        assert data["email"] == new_email
        assert data["is_verified"] is False

    async def test_a_taken_username_is_rejected(self, client: AsyncClient) -> None:
        first = await register(client)
        second = await register(client)

        response = await client.patch(
            f"{USERS}/me",
            headers=bearer(second["access_token"]),
            json={"username": first["user"]["username"]},
        )

        assert response.status_code == 409
        assert response.json()["meta"]["error"]["code"] == "user_already_exists"

    async def test_a_taken_email_is_rejected(self, client: AsyncClient) -> None:
        first = await register(client)
        second = await register(client)

        response = await client.patch(
            f"{USERS}/me",
            headers=bearer(second["access_token"]),
            json={"email": first["user"]["email"]},
        )

        assert response.status_code == 409

    async def test_keeping_your_own_username_is_allowed(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.patch(
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"username": account["user"]["username"]},
        )

        assert response.status_code == 200

    async def test_privileged_fields_cannot_be_set(self, client: AsyncClient) -> None:
        """Extra keys are ignored, so a payload cannot grant itself privileges."""
        account = await register(client)

        response = await client.patch(
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"bio": "hi", "is_superuser": True, "is_verified": True, "is_active": False},
        )

        data = response.json()["data"]
        assert data["is_superuser"] is False
        assert data["is_verified"] is False
        assert data["is_active"] is True

    @pytest.mark.parametrize(
        "payload",
        [
            {"country": "Pakistan"},
            {"timezone": "Mars/Olympus"},
            {"language": "english"},
            {"username": "no"},
            {"email": "not-an-email"},
            {"bio": "x" * 501},
        ],
    )
    async def test_invalid_values_are_rejected(
        self, client: AsyncClient, payload: dict[str, Any]
    ) -> None:
        account = await register(client)

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json=payload
        )

        assert response.status_code == 422

    async def test_an_empty_update_is_rejected(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.patch(
            f"{USERS}/me", headers=bearer(account["access_token"]), json={}
        )

        assert response.status_code == 422

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        assert (await client.patch(f"{USERS}/me", json={"bio": "hi"})).status_code == 401


class TestProfilePicture:
    """Uploads are validated by content and stored under a generated key."""

    async def test_a_png_is_accepted(self, client: AsyncClient, storage: LocalFileStorage) -> None:
        account = await register(client)

        response = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("avatar.png", PNG, "image/png")},
        )

        assert response.status_code == 201
        data = assert_envelope(response.json())["data"]
        assert data["content_type"] == "image/png"
        assert data["size_bytes"] == len(PNG)
        key = data["profile_picture_url"].removeprefix("/media/")
        assert (storage.root / key).read_bytes() == PNG

    @pytest.mark.parametrize(
        ("content", "expected"),
        [(JPEG, "image/jpeg"), (PNG, "image/png"), (WEBP, "image/webp")],
        ids=["jpeg", "png", "webp"],
    )
    async def test_every_allowed_format_is_accepted(
        self, client: AsyncClient, content: bytes, expected: str
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("avatar.bin", content, "application/octet-stream")},
        )

        assert response.status_code == 201
        assert response.json()["data"]["content_type"] == expected

    async def test_the_url_appears_on_the_profile(self, client: AsyncClient) -> None:
        account = await register(client)
        upload = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("avatar.png", PNG, "image/png")},
        )

        profile = await client.get(f"{USERS}/me", headers=bearer(account["access_token"]))

        assert (
            profile.json()["data"]["profile_picture_url"]
            == upload.json()["data"]["profile_picture_url"]
        )

    async def test_a_disallowed_format_is_rejected(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("animation.gif", GIF, "image/gif")},
        )

        assert response.status_code == 422
        assert response.json()["meta"]["error"]["code"] == "invalid_image"

    async def test_a_spoofed_content_type_does_not_help(self, client: AsyncClient) -> None:
        """Claiming to be a PNG does not make a GIF one."""
        account = await register(client)

        response = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("avatar.png", GIF, "image/png")},
        )

        assert response.status_code == 422

    async def test_an_oversized_upload_is_rejected(self, client: AsyncClient) -> None:
        account = await register(client)
        oversized = PNG + b"\x00" * (5 * 1024 * 1024)

        response = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("big.png", oversized, "image/png")},
        )

        assert response.status_code == 413
        assert response.json()["meta"]["error"]["code"] == "file_too_large"

    async def test_replacing_a_picture_deletes_the_previous_file(
        self, client: AsyncClient, storage: LocalFileStorage
    ) -> None:
        account = await register(client)
        first = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("a.png", PNG, "image/png")},
        )
        old_key = first.json()["data"]["profile_picture_url"].removeprefix("/media/")

        second = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("b.jpg", JPEG, "image/jpeg")},
        )
        new_key = second.json()["data"]["profile_picture_url"].removeprefix("/media/")

        assert not (storage.root / old_key).exists()
        assert (storage.root / new_key).exists()

    async def test_a_picture_can_be_removed(
        self, client: AsyncClient, storage: LocalFileStorage
    ) -> None:
        account = await register(client)
        upload = await client.post(
            f"{USERS}/me/profile-picture",
            headers=bearer(account["access_token"]),
            files={"file": ("a.png", PNG, "image/png")},
        )
        key = upload.json()["data"]["profile_picture_url"].removeprefix("/media/")

        response = await client.delete(
            f"{USERS}/me/profile-picture", headers=bearer(account["access_token"])
        )

        assert response.status_code == 200
        assert response.json()["data"]["profile_picture_url"] is None
        assert not (storage.root / key).exists()

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.post(
            f"{USERS}/me/profile-picture", files={"file": ("a.png", PNG, "image/png")}
        )

        assert response.status_code == 401


class TestPublicProfile:
    """What one user may see about another is deliberately narrow."""

    async def test_it_returns_the_public_fields(self, client: AsyncClient) -> None:
        owner = await register(client)
        await client.patch(
            f"{USERS}/me",
            headers=bearer(owner["access_token"]),
            json={"first_name": "Mubashir", "bio": "Hello", "city": "Karachi", "country": "PK"},
        )
        viewer = await register(client)

        response = await client.get(
            f"{USERS}/{owner['user']['id']}", headers=bearer(viewer["access_token"])
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["username"] == owner["user"]["username"]
        assert data["display_name"] == "Mubashir"
        assert data["bio"] == "Hello"

    async def test_it_hides_private_fields(self, client: AsyncClient) -> None:
        owner = await register(client)
        viewer = await register(client)

        response = await client.get(
            f"{USERS}/{owner['user']['id']}", headers=bearer(viewer["access_token"])
        )
        data = response.json()["data"]

        assert "email" not in data
        assert "id" not in data
        assert "is_superuser" not in data
        assert "hashed_password" not in response.text
        assert owner["user"]["email"] not in response.text

    async def test_an_unknown_account_is_not_found(self, client: AsyncClient) -> None:
        viewer = await register(client)

        response = await client.get(
            f"{USERS}/{uuid.uuid4()}", headers=bearer(viewer["access_token"])
        )

        assert response.status_code == 404
        assert response.json()["meta"]["error"]["code"] == "user_not_found"

    async def test_a_closed_account_is_not_found(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        owner = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(owner["user"]["id"]))
        await repository.soft_delete(user)
        viewer = await register(client)

        response = await client.get(
            f"{USERS}/{owner['user']['id']}", headers=bearer(viewer["access_token"])
        )

        assert response.status_code == 404

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        owner = await register(client)

        assert (await client.get(f"{USERS}/{owner['user']['id']}")).status_code == 401


class TestAccountClosure:
    """Closing an account is a soft delete that ends the session."""

    async def test_the_account_is_soft_deleted(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)

        response = await client.request(
            "DELETE",
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"password": PASSWORD, "confirm": True},
        )

        assert response.status_code == 200
        user = await UserRepository(session).get(uuid.UUID(account["user"]["id"]))
        assert user is not None
        assert user.is_active is False
        assert user.deleted_at is not None

    async def test_the_session_ends_immediately(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.request(
            "DELETE",
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"password": PASSWORD, "confirm": True},
        )

        after = await client.get(f"{USERS}/me", headers=bearer(account["access_token"]))

        assert after.status_code == 401

    async def test_a_closed_account_cannot_sign_in(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.request(
            "DELETE",
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"password": PASSWORD, "confirm": True},
        )

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": PASSWORD}
        )

        assert response.status_code == 403

    async def test_a_wrong_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.request(
            "DELETE",
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"password": "Wr0ng!Passw0rd", "confirm": True},
        )

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_credentials"

    async def test_closure_must_be_confirmed(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.request(
            "DELETE",
            f"{USERS}/me",
            headers=bearer(account["access_token"]),
            json={"password": PASSWORD, "confirm": False},
        )

        assert response.status_code == 422

    async def test_deactivation_leaves_the_account_recoverable(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)

        response = await client.post(
            f"{USERS}/me/deactivate", headers=bearer(account["access_token"])
        )

        assert response.status_code == 200
        user = await UserRepository(session).get(uuid.UUID(account["user"]["id"]))
        assert user.is_active is False
        assert user.deleted_at is None


class TestAdministration:
    """Search and reactivation are restricted to superusers."""

    async def test_search_requires_privileges(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(USERS, headers=bearer(account["access_token"]))

        assert response.status_code == 403
        assert response.json()["meta"]["error"]["code"] == "forbidden"

    async def test_a_superuser_can_list_accounts(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        await register(client)

        response = await client.get(USERS, headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        body = assert_envelope(response.json())
        assert body["meta"]["pagination"]["total_items"] >= 2
        assert isinstance(body["data"], list)

    async def test_search_matches_username_and_email(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        target = await register(client)

        by_username = await client.get(
            USERS,
            headers=bearer(admin["access_token"]),
            params={"q": target["user"]["username"]},
        )
        by_email = await client.get(
            USERS, headers=bearer(admin["access_token"]), params={"q": target["user"]["email"]}
        )

        assert [item["id"] for item in by_username.json()["data"]] == [target["user"]["id"]]
        assert [item["id"] for item in by_email.json()["data"]] == [target["user"]["id"]]

    async def test_results_are_paginated(self, client: AsyncClient, session: AsyncSession) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        for _ in range(3):
            await register(client)

        response = await client.get(
            USERS, headers=bearer(admin["access_token"]), params={"page": 1, "page_size": 2}
        )

        body = response.json()
        assert len(body["data"]) == 2
        assert body["meta"]["pagination"]["page_size"] == 2
        assert body["meta"]["pagination"]["has_next"] is True

    async def test_results_can_be_sorted(self, client: AsyncClient, session: AsyncSession) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        await register(client)

        response = await client.get(
            USERS,
            headers=bearer(admin["access_token"]),
            params={"sort_by": "username", "sort_order": "asc", "page_size": 100},
        )

        usernames = [item["username"] for item in response.json()["data"]]
        assert usernames == sorted(usernames)

    async def test_closed_accounts_are_hidden_by_default(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        closed = await register(client)
        repository = UserRepository(session)
        await repository.soft_delete(await repository.get(uuid.UUID(closed["user"]["id"])))

        default = await client.get(
            USERS, headers=bearer(admin["access_token"]), params={"page_size": 100}
        )
        including = await client.get(
            USERS,
            headers=bearer(admin["access_token"]),
            params={"include_deleted": True, "page_size": 100},
        )

        assert closed["user"]["id"] not in [item["id"] for item in default.json()["data"]]
        assert closed["user"]["id"] in [item["id"] for item in including.json()["data"]]

    async def test_filtering_by_state(self, client: AsyncClient, session: AsyncSession) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        inactive = await register(client)
        repository = UserRepository(session)
        await repository.set_active(
            await repository.get(uuid.UUID(inactive["user"]["id"])), active=False
        )

        response = await client.get(
            USERS,
            headers=bearer(admin["access_token"]),
            params={"is_active": False, "page_size": 100},
        )

        ids = [item["id"] for item in response.json()["data"]]
        assert inactive["user"]["id"] in ids
        assert admin["user"]["id"] not in ids

    async def test_an_admin_can_reactivate_an_account(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])
        closed = await register(client)
        repository = UserRepository(session)
        await repository.soft_delete(await repository.get(uuid.UUID(closed["user"]["id"])))

        response = await client.post(
            f"{USERS}/{closed['user']['id']}/reactivate", headers=bearer(admin["access_token"])
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["is_active"] is True
        assert data["deleted_at"] is None

    async def test_reactivation_requires_privileges(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{USERS}/{account['user']['id']}/reactivate", headers=bearer(account["access_token"])
        )

        assert response.status_code == 403

    async def test_statistics_are_reported(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        admin = await register(client)
        await make_superuser(session, admin["user"]["id"])

        response = await client.get(f"{USERS}/statistics", headers=bearer(admin["access_token"]))

        assert response.status_code == 200
        data = response.json()["data"]
        assert set(data) == {"total", "active", "inactive", "verified", "deleted"}
        assert data["total"] >= 1
        assert data["verified"] <= data["total"]
