"""End-to-end tests for the authentication endpoints.

These exercise the real stack — routes, dependencies, services, repositories,
PostgreSQL and Redis — so they are skipped unless ``QUERYLY_DB_TESTS=1`` is
set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_auth_api.py

Every test runs inside a transaction that is rolled back, and the Redis keys
written along the way are removed afterwards, so nothing is left behind.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import close_database, db_manager, get_db_session, init_database
from app.core.redis import close_redis, init_redis, redis_manager
from app.core.tokens import TokenType, create_token
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the authentication integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
NEW_PASSWORD = "An0ther!Passw0rd"
AUTH = "/api/v1/auth"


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


@pytest_asyncio.fixture
async def client(session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """Return an HTTP client whose requests share the rolled-back session."""
    from app.main import create_application

    application: FastAPI = create_application(get_settings())
    application.dependency_overrides[get_db_session] = lambda: session

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


@pytest_asyncio.fixture(autouse=True)
async def clean_cache(infrastructure: None) -> AsyncIterator[None]:
    """Remove the auth keys a test wrote to Redis."""
    yield
    settings: Settings = get_settings()
    client = redis_manager.client
    for namespace in ("auth:revoked", "auth:reset"):
        keys = [key async for key in client.scan_iter(f"{settings.REDIS_KEY_PREFIX}:{namespace}:*")]
        if keys:
            await client.delete(*keys)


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
    return assert_envelope(response.json())["data"]


def bearer(access_token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {access_token}"}


class TestRegistration:
    """Account creation, validation and duplicate handling."""

    async def test_register_returns_tokens_and_the_account(self, client: AsyncClient) -> None:
        payload = credentials()

        response = await client.post(f"{AUTH}/register", json=payload)

        assert response.status_code == 201
        data = assert_envelope(response.json())["data"]
        assert data["user"]["email"] == payload["email"]
        assert data["user"]["is_active"] is True
        assert data["user"]["is_superuser"] is False
        assert data["token_type"] == "bearer"
        assert data["access_token"] and data["refresh_token"]

    async def test_the_password_digest_is_never_returned(self, client: AsyncClient) -> None:
        response = await client.post(f"{AUTH}/register", json=credentials())

        assert "hashed_password" not in response.text
        assert PASSWORD not in response.text

    async def test_the_email_is_normalised(self, client: AsyncClient) -> None:
        payload = credentials()
        payload["email"] = payload["email"].upper()

        data = (await client.post(f"{AUTH}/register", json=payload)).json()["data"]

        assert data["user"]["email"] == payload["email"].lower()

    async def test_a_duplicate_email_is_rejected(self, client: AsyncClient) -> None:
        payload = credentials()
        await client.post(f"{AUTH}/register", json=payload)

        response = await client.post(
            f"{AUTH}/register", json=payload | {"username": f"other_{uuid.uuid4().hex[:8]}"}
        )

        assert response.status_code == 409
        body = assert_envelope(response.json(), success=False)
        assert body["meta"]["error"]["code"] == "user_already_exists"

    async def test_a_duplicate_username_is_rejected(self, client: AsyncClient) -> None:
        payload = credentials()
        await client.post(f"{AUTH}/register", json=payload)

        response = await client.post(
            f"{AUTH}/register", json=payload | {"email": f"{uuid.uuid4().hex[:8]}@queryly-test.dev"}
        )

        assert response.status_code == 409

    @pytest.mark.parametrize(
        "password", ["Sh0rt!", "nouppercase1!", "NOLOWERCASE1!", "NoNumbers!!", "NoSpecial123"]
    )
    async def test_weak_passwords_are_rejected(self, client: AsyncClient, password: str) -> None:
        response = await client.post(f"{AUTH}/register", json=credentials(password=password))

        assert response.status_code == 422
        body = assert_envelope(response.json(), success=False)
        assert body["meta"]["error"]["code"] in {"weak_password", "validation_error"}

    @pytest.mark.parametrize("email", ["not-an-email", "missing@tld", ""])
    async def test_invalid_emails_are_rejected(self, client: AsyncClient, email: str) -> None:
        response = await client.post(f"{AUTH}/register", json=credentials(email=email))

        assert response.status_code == 422

    @pytest.mark.parametrize("username", ["ab", "has space", "_leading"])
    async def test_invalid_usernames_are_rejected(self, client: AsyncClient, username: str) -> None:
        response = await client.post(f"{AUTH}/register", json=credentials(username=username))

        assert response.status_code == 422


class TestLogin:
    """Credential verification and enumeration resistance."""

    async def test_login_with_an_email(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": PASSWORD}
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["user"]["id"] == account["user"]["id"]
        assert data["access_token"] != account["access_token"]

    async def test_login_with_a_username(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["username"], "password": PASSWORD}
        )

        assert response.status_code == 200

    async def test_login_records_the_last_sign_in(self, client: AsyncClient) -> None:
        account = await register(client)
        assert account["user"]["last_login"] is None

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": PASSWORD}
        )

        assert response.json()["data"]["user"]["last_login"] is not None

    async def test_a_wrong_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": "Wr0ng!Passw0rd"}
        )

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_credentials"

    async def test_an_unknown_account_is_refused_identically(self, client: AsyncClient) -> None:
        account = await register(client)

        wrong_password = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": "Wr0ng!Passw0rd"}
        )
        unknown_account = await client.post(
            f"{AUTH}/login", json={"email": "nobody@queryly-test.dev", "password": "Wr0ng!Passw0rd"}
        )

        assert wrong_password.status_code == unknown_account.status_code == 401
        assert wrong_password.json()["message"] == unknown_account.json()["message"]
        assert (
            wrong_password.json()["meta"]["error"]["code"]
            == unknown_account.json()["meta"]["error"]["code"]
        )

    async def test_a_deactivated_account_cannot_sign_in(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.repositories.user_repository import UserRepository

        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))
        await repository.set_active(user, active=False)

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": PASSWORD}
        )

        assert response.status_code == 403
        assert response.json()["meta"]["error"]["code"] == "inactive_user"


class TestProtectedRoutes:
    """`/auth/me` accepts only a live access token."""

    async def test_the_current_user_is_returned(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.get(f"{AUTH}/me", headers=bearer(account["access_token"]))

        assert response.status_code == 200
        assert assert_envelope(response.json())["data"]["id"] == account["user"]["id"]

    async def test_a_missing_header_is_refused(self, client: AsyncClient) -> None:
        response = await client.get(f"{AUTH}/me")

        assert response.status_code == 401
        body = assert_envelope(response.json(), success=False)
        assert body["meta"]["error"]["code"] == "unauthorized"
        assert response.headers["WWW-Authenticate"].startswith("Bearer")

    async def test_a_non_bearer_scheme_is_refused(self, client: AsyncClient) -> None:
        response = await client.get(f"{AUTH}/me", headers={"Authorization": "Basic dXNlcjpwYXNz"})

        assert response.status_code == 401

    async def test_a_garbage_token_is_refused(self, client: AsyncClient) -> None:
        response = await client.get(f"{AUTH}/me", headers=bearer("not-a-real-token"))

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_token"

    async def test_an_expired_token_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)
        expired, _ = create_token(
            account["user"]["id"], token_type=TokenType.ACCESS, expires_in_seconds=-3600
        )

        response = await client.get(f"{AUTH}/me", headers=bearer(expired))

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "expired_token"

    async def test_a_refresh_token_is_not_accepted_as_an_access_token(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)

        response = await client.get(f"{AUTH}/me", headers=bearer(account["refresh_token"]))

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_token"

    async def test_a_token_for_a_deleted_account_is_refused(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.repositories.user_repository import UserRepository

        account = await register(client)
        await UserRepository(session).delete_by_id(uuid.UUID(account["user"]["id"]))

        response = await client.get(f"{AUTH}/me", headers=bearer(account["access_token"]))

        assert response.status_code == 401


class TestRefresh:
    """Refresh tokens rotate and cannot be replayed."""

    async def test_refresh_returns_a_new_pair(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/refresh", json={"refresh_token": account["refresh_token"]}
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["access_token"] != account["access_token"]
        assert data["refresh_token"] != account["refresh_token"]

    async def test_the_new_access_token_works(self, client: AsyncClient) -> None:
        account = await register(client)
        refreshed = (
            await client.post(f"{AUTH}/refresh", json={"refresh_token": account["refresh_token"]})
        ).json()["data"]

        response = await client.get(f"{AUTH}/me", headers=bearer(refreshed["access_token"]))

        assert response.status_code == 200

    async def test_a_used_refresh_token_is_rejected(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.post(f"{AUTH}/refresh", json={"refresh_token": account["refresh_token"]})

        replay = await client.post(
            f"{AUTH}/refresh", json={"refresh_token": account["refresh_token"]}
        )

        assert replay.status_code == 401
        assert replay.json()["meta"]["error"]["code"] == "revoked_token"

    async def test_an_access_token_cannot_be_used_to_refresh(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/refresh", json={"refresh_token": account["access_token"]}
        )

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_token"

    async def test_a_garbage_refresh_token_is_rejected(self, client: AsyncClient) -> None:
        response = await client.post(f"{AUTH}/refresh", json={"refresh_token": "nonsense"})

        assert response.status_code == 401


class TestLogout:
    """Signing out revokes the tokens it was given."""

    async def test_logout_revokes_the_access_token(self, client: AsyncClient) -> None:
        account = await register(client)

        logout = await client.post(
            f"{AUTH}/logout", json={}, headers=bearer(account["access_token"])
        )
        after = await client.get(f"{AUTH}/me", headers=bearer(account["access_token"]))

        assert logout.status_code == 200
        assert after.status_code == 401
        assert after.json()["meta"]["error"]["code"] == "revoked_token"

    async def test_logout_revokes_the_refresh_token(self, client: AsyncClient) -> None:
        account = await register(client)

        await client.post(
            f"{AUTH}/logout",
            json={"refresh_token": account["refresh_token"]},
            headers=bearer(account["access_token"]),
        )
        refresh = await client.post(
            f"{AUTH}/refresh", json={"refresh_token": account["refresh_token"]}
        )

        assert refresh.status_code == 401

    async def test_logout_requires_authentication(self, client: AsyncClient) -> None:
        assert (await client.post(f"{AUTH}/logout", json={})).status_code == 401

    async def test_logout_tolerates_an_unusable_refresh_token(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/logout",
            json={"refresh_token": "not-a-token"},
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 200


class TestChangePassword:
    """Changing a password requires proving the current one."""

    async def test_the_password_can_be_changed(self, client: AsyncClient) -> None:
        account = await register(client)

        change = await client.post(
            f"{AUTH}/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=bearer(account["access_token"]),
        )
        signed_in = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": NEW_PASSWORD}
        )

        assert change.status_code == 200
        assert signed_in.status_code == 200

    async def test_the_old_password_stops_working(self, client: AsyncClient) -> None:
        account = await register(client)
        await client.post(
            f"{AUTH}/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers=bearer(account["access_token"]),
        )

        response = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": PASSWORD}
        )

        assert response.status_code == 401

    async def test_a_wrong_current_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/change-password",
            json={"current_password": "Wr0ng!Passw0rd", "new_password": NEW_PASSWORD},
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_credentials"

    async def test_a_weak_new_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/change-password",
            json={"current_password": PASSWORD, "new_password": "weak"},
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 422

    async def test_reusing_the_same_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/change-password",
            json={"current_password": PASSWORD, "new_password": PASSWORD},
            headers=bearer(account["access_token"]),
        )

        assert response.status_code == 422

    async def test_authentication_is_required(self, client: AsyncClient) -> None:
        response = await client.post(
            f"{AUTH}/change-password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )

        assert response.status_code == 401


class TestPasswordReset:
    """The reset flow is single-use and does not leak account existence."""

    async def test_a_reset_token_is_issued_for_a_known_address(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/forgot-password", json={"email": account["user"]["email"]}
        )

        assert response.status_code == 200
        data = assert_envelope(response.json())["data"]
        assert data["email_sent"] is True
        assert data["reset_token"]

    async def test_an_unknown_address_gets_the_same_response(self, client: AsyncClient) -> None:
        account = await register(client)

        known = await client.post(
            f"{AUTH}/forgot-password", json={"email": account["user"]["email"]}
        )
        unknown = await client.post(
            f"{AUTH}/forgot-password", json={"email": "nobody@queryly-test.dev"}
        )

        assert known.status_code == unknown.status_code == 200
        assert known.json()["message"] == unknown.json()["message"]
        assert unknown.json()["data"]["email_sent"] is True
        assert unknown.json()["data"]["reset_token"] is None

    async def test_the_password_can_be_reset(self, client: AsyncClient) -> None:
        account = await register(client)
        token = (
            await client.post(f"{AUTH}/forgot-password", json={"email": account["user"]["email"]})
        ).json()["data"]["reset_token"]

        reset = await client.post(
            f"{AUTH}/reset-password", json={"token": token, "new_password": NEW_PASSWORD}
        )
        signed_in = await client.post(
            f"{AUTH}/login", json={"email": account["user"]["email"], "password": NEW_PASSWORD}
        )

        assert reset.status_code == 200
        assert signed_in.status_code == 200

    async def test_a_reset_token_works_only_once(self, client: AsyncClient) -> None:
        account = await register(client)
        token = (
            await client.post(f"{AUTH}/forgot-password", json={"email": account["user"]["email"]})
        ).json()["data"]["reset_token"]
        await client.post(
            f"{AUTH}/reset-password", json={"token": token, "new_password": NEW_PASSWORD}
        )

        replay = await client.post(
            f"{AUTH}/reset-password", json={"token": token, "new_password": "Third!Passw0rd"}
        )

        assert replay.status_code == 401
        assert replay.json()["meta"]["error"]["code"] == "revoked_token"

    async def test_issuing_a_new_token_invalidates_the_previous_one(
        self, client: AsyncClient
    ) -> None:
        account = await register(client)
        email = account["user"]["email"]
        first = (await client.post(f"{AUTH}/forgot-password", json={"email": email})).json()[
            "data"
        ]["reset_token"]
        second = (await client.post(f"{AUTH}/forgot-password", json={"email": email})).json()[
            "data"
        ]["reset_token"]

        stale = await client.post(
            f"{AUTH}/reset-password", json={"token": first, "new_password": NEW_PASSWORD}
        )
        current = await client.post(
            f"{AUTH}/reset-password", json={"token": second, "new_password": NEW_PASSWORD}
        )

        assert stale.status_code == 401
        assert current.status_code == 200

    async def test_an_access_token_cannot_reset_a_password(self, client: AsyncClient) -> None:
        account = await register(client)

        response = await client.post(
            f"{AUTH}/reset-password",
            json={"token": account["access_token"], "new_password": NEW_PASSWORD},
        )

        assert response.status_code == 401
        assert response.json()["meta"]["error"]["code"] == "invalid_token"

    async def test_a_weak_new_password_is_refused(self, client: AsyncClient) -> None:
        account = await register(client)
        token = (
            await client.post(f"{AUTH}/forgot-password", json={"email": account["user"]["email"]})
        ).json()["data"]["reset_token"]

        response = await client.post(
            f"{AUTH}/reset-password", json={"token": token, "new_password": "weak"}
        )

        assert response.status_code == 422


class TestAuthorization:
    """Role dependencies gate access beyond mere authentication."""

    async def test_a_regular_account_is_not_a_superuser(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.core.dependencies import get_current_superuser
        from app.repositories.user_repository import UserRepository

        account = await register(client)
        user = await UserRepository(session).get(uuid.UUID(account["user"]["id"]))

        assert user.is_superuser is False
        assert get_current_superuser is not None

    async def test_a_superuser_passes_the_privilege_check(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.core.dependencies import get_current_superuser
        from app.core.exceptions import ForbiddenError
        from app.repositories.user_repository import UserRepository

        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))

        with pytest.raises(ForbiddenError):
            await get_current_superuser(user)

        await repository.update(user, is_superuser=True)
        assert await get_current_superuser(user) is user

    async def test_an_inactive_account_fails_the_active_check(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        from app.core.dependencies import get_current_active_user
        from app.core.exceptions import InactiveUserError
        from app.repositories.user_repository import UserRepository

        account = await register(client)
        repository = UserRepository(session)
        user = await repository.get(uuid.UUID(account["user"]["id"]))
        await repository.set_active(user, active=False)

        with pytest.raises(InactiveUserError):
            await get_current_active_user(user)
