"""End-to-end tests for property photographs.

PostgreSQL is real here: what these prove — that a photograph belongs to one
listing and cannot be reached through another, that only whoever manages a
listing may change its imagery, that deleting the lead image promotes the next
— is all about state that outlives the request, and a stubbed store would
prove none of it.

Files are written to a throwaway media root rather than the deployment's, so a
test never leaves anything behind in ``media/``.

Skipped unless ``QUERYLY_DB_TESTS=1`` is set:

    QUERYLY_DB_TESTS=1 uv run pytest tests/test_property_images_api.py
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.enums import ListingType, PropertyType
from app.core.config import Settings, get_settings
from app.core.database import (
    close_database,
    db_manager,
    get_db_session,
    get_session_factory,
    init_database,
)
from app.core.dependencies import get_file_storage
from app.core.redis import close_redis, init_redis
from app.core.storage import LocalFileStorage
from app.repositories.property_repository import PropertyRepository
from app.repositories.user_repository import UserRepository
from tests.conftest import assert_envelope

pytestmark = pytest.mark.skipif(
    os.environ.get("QUERYLY_DB_TESTS") != "1",
    reason="Set QUERYLY_DB_TESTS=1 to run the property-image integration tests.",
)

PASSWORD = "Str0ng!Passw0rd"
AUTH = "/api/v1/auth"
PROPERTIES = "/api/v1/properties"

#: Real leading bytes for each format. The upload path identifies a file by
#: these, so a test that sent "PNG"-labelled rubbish would be testing nothing.
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 12 + b"living-room"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 12 + b"kitchen"
#: A shell script wearing a photograph's name and content type.
DISGUISED_SCRIPT = b"#!/bin/sh\nrm -rf /\n" + b"\x00" * 16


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
def media_root(tmp_path: Path) -> Path:
    """Return a throwaway directory for uploaded files."""
    return tmp_path / "media"


@pytest_asyncio.fixture
async def client(session: AsyncSession, media_root: Path) -> AsyncIterator[AsyncClient]:
    """Return a client sharing the rolled-back session and a temporary store."""
    from app.main import create_application

    @asynccontextmanager
    async def test_session_scope() -> AsyncIterator[AsyncSession]:
        yield session

    settings: Settings = get_settings()
    storage = LocalFileStorage(settings.model_copy(update={"MEDIA_ROOT": media_root}))

    application: FastAPI = create_application(settings)
    application.dependency_overrides[get_db_session] = lambda: session
    application.dependency_overrides[get_session_factory] = lambda: test_session_scope
    application.dependency_overrides[get_file_storage] = lambda: storage

    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client

    application.dependency_overrides.clear()


async def register(client: AsyncClient) -> dict[str, Any]:
    """Register an account and return its token pair and profile."""
    suffix = uuid.uuid4().hex[:12]
    response = await client.post(
        f"{AUTH}/register",
        json={
            "email": f"{suffix}@queryly-test.dev",
            "username": f"user_{suffix}",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


def bearer(token: str) -> dict[str, str]:
    """Return the Authorization header for an access token."""
    return {"Authorization": f"Bearer {token}"}


async def make_property(session: AsyncSession, owner_id: str | None = None) -> str:
    """Create a listing, optionally managed by an account, and return its id."""
    repository = PropertyRepository(session)
    listing = await repository.create(
        title="3 Bedroom Apartment in F-11",
        description="A test listing.",
        city="Islamabad",
        area="F-11",
        address="House 1, Street 1, F-11, Islamabad",
        property_type=PropertyType.APARTMENT,
        listing_type=ListingType.SALE,
        price=42_500_000,
        bedrooms=3,
        bathrooms=2,
        area_sqft=1850,
        owner_user_id=uuid.UUID(owner_id) if owner_id else None,
    )
    return str(listing.id)


async def promote(session: AsyncSession, user_id: str) -> None:
    """Grant platform privileges to an account."""
    repository = UserRepository(session)
    user = await repository.get(uuid.UUID(user_id))
    await repository.update(user, is_superuser=True)


async def upload(
    client: AsyncClient,
    token: str,
    property_id: str,
    *,
    content: bytes = PNG,
    filename: str = "living-room.png",
    content_type: str = "image/png",
    **form: Any,
) -> Any:
    """Post a photograph to a listing and return the raw response."""
    return await client.post(
        f"{PROPERTIES}/{property_id}/images",
        headers=bearer(token),
        files={"file": (filename, content, content_type)},
        data={key: str(value).lower() for key, value in form.items()},
    )


@pytest_asyncio.fixture
async def owner(client: AsyncClient) -> dict[str, Any]:
    """Return an account that manages a listing."""
    return await register(client)


class TestUpload:
    """Storing a photograph against a listing."""

    async def test_a_photograph_is_stored(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(client, owner["access_token"], property_id)

        assert response.status_code == 201, response.text
        data = assert_envelope(response.json())["data"]
        assert data["property_id"] == property_id
        assert data["content_type"] == "image/png"
        assert data["size_bytes"] == len(PNG)
        assert data["original_filename"] == "living-room.png"

    async def test_it_is_filed_under_its_property(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """The listing's identifier is part of the key, not a column beside it."""
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(client, owner["access_token"], property_id)

        key = response.json()["data"]["storage_key"]
        assert key.startswith(f"properties/{property_id}/")
        assert response.json()["data"]["url"] == f"/media/{key}"

    async def test_the_file_reaches_the_store(
        self,
        client: AsyncClient,
        session: AsyncSession,
        owner: dict[str, Any],
        media_root: Path,
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(client, owner["access_token"], property_id)

        key = response.json()["data"]["storage_key"]
        assert (media_root / key).read_bytes() == PNG

    async def test_the_first_photograph_leads_the_listing(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """Even unasked: one picture in the gallery and none showing is absurd."""
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(client, owner["access_token"], property_id, is_primary=False)

        assert response.json()["data"]["is_primary"] is True

    async def test_a_later_photograph_joins_the_gallery(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], property_id)

        response = await upload(
            client,
            owner["access_token"],
            property_id,
            content=JPEG,
            filename="kitchen.jpg",
            content_type="image/jpeg",
        )

        data = response.json()["data"]
        assert data["is_primary"] is False
        assert data["storage_key"].startswith(f"properties/{property_id}/gallery/")

    async def test_a_new_primary_demotes_the_previous_one(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """Replacing the lead image must not delete the one it replaced."""
        property_id = await make_property(session, owner["user"]["id"])
        first = (await upload(client, owner["access_token"], property_id)).json()["data"]

        await upload(
            client,
            owner["access_token"],
            property_id,
            content=JPEG,
            filename="kitchen.jpg",
            content_type="image/jpeg",
            is_primary=True,
        )

        listed = (await client.get(f"{PROPERTIES}/{property_id}/images")).json()["data"]
        assert len(listed) == 2
        assert [image["id"] for image in listed if image["is_primary"]] != [first["id"]]

    async def test_an_administrator_may_upload_to_an_unclaimed_listing(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        account = await register(client)
        await promote(session, account["user"]["id"])
        property_id = await make_property(session)

        response = await upload(client, account["access_token"], property_id)

        assert response.status_code == 201, response.text


class TestValidation:
    """A file is judged by its bytes."""

    async def test_a_disguised_script_is_rejected(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(
            client,
            owner["access_token"],
            property_id,
            content=DISGUISED_SCRIPT,
            filename="kitchen.jpg",
            content_type="image/jpeg",
        )

        assert response.status_code == 422
        assert_envelope(response.json(), success=False)

    async def test_a_document_is_rejected(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(
            client,
            owner["access_token"],
            property_id,
            content=b"%PDF-1.7" + b"\x00" * 16,
            filename="brochure.pdf",
            content_type="application/pdf",
        )

        assert response.status_code == 422

    async def test_an_empty_file_is_rejected(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await upload(client, owner["access_token"], property_id, content=b"")

        assert response.status_code == 422

    async def test_an_oversized_file_is_rejected(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        oversized = PNG + b"\x00" * (11 * 1024 * 1024)

        response = await upload(client, owner["access_token"], property_id, content=oversized)

        assert response.status_code == 413
        assert response.json()["meta"]["error"]["code"] == "file_too_large"

    async def test_nothing_is_stored_when_validation_fails(
        self,
        client: AsyncClient,
        session: AsyncSession,
        owner: dict[str, Any],
        media_root: Path,
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        await upload(
            client,
            owner["access_token"],
            property_id,
            content=DISGUISED_SCRIPT,
            filename="evil.jpg",
            content_type="image/jpeg",
        )

        listed = (await client.get(f"{PROPERTIES}/{property_id}/images")).json()["data"]
        assert listed == []
        assert not list((media_root / "properties").rglob("*.jpg"))


class TestAuthorisation:
    """Only whoever manages a listing may change its imagery."""

    async def test_an_anonymous_upload_is_refused(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        property_id = await make_property(session)

        response = await client.post(
            f"{PROPERTIES}/{property_id}/images",
            files={"file": ("x.png", PNG, "image/png")},
        )

        assert response.status_code == 401

    async def test_a_stranger_cannot_upload(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        stranger = await register(client)

        response = await upload(client, stranger["access_token"], property_id)

        assert response.status_code == 403
        assert response.json()["meta"]["error"]["code"] == "forbidden"

    async def test_an_unclaimed_listing_is_administrators_only(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        """An unowned listing is not an open one."""
        account = await register(client)
        property_id = await make_property(session)

        response = await upload(client, account["access_token"], property_id)

        assert response.status_code == 403

    async def test_a_stranger_cannot_delete(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]
        stranger = await register(client)

        response = await client.delete(
            f"{PROPERTIES}/{property_id}/images/{image['id']}",
            headers=bearer(stranger["access_token"]),
        )

        assert response.status_code == 403
        listed = (await client.get(f"{PROPERTIES}/{property_id}/images")).json()["data"]
        assert len(listed) == 1

    async def test_uploading_to_a_missing_listing_is_a_404(
        self, client: AsyncClient, owner: dict[str, Any]
    ) -> None:
        response = await upload(client, owner["access_token"], str(uuid.uuid4()))

        assert response.status_code == 404
        assert response.json()["meta"]["error"]["code"] == "property_not_found"


class TestIsolation:
    """One listing's photographs are unreachable through another."""

    async def test_an_image_cannot_be_deleted_through_another_listing(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """Scoping, not authorisation, is what refuses this.

        Both listings are managed by the same account, so the ownership check
        passes and the ``property_id`` filter is the only thing standing in the
        way.
        """
        first = await make_property(session, owner["user"]["id"])
        second = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], first)).json()["data"]

        response = await client.delete(
            f"{PROPERTIES}/{second}/images/{image['id']}",
            headers=bearer(owner["access_token"]),
        )

        assert response.status_code == 404
        assert response.json()["meta"]["error"]["code"] == "property_image_not_found"

    async def test_an_image_cannot_be_updated_through_another_listing(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        first = await make_property(session, owner["user"]["id"])
        second = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], first)).json()["data"]

        response = await client.patch(
            f"{PROPERTIES}/{second}/images/{image['id']}",
            headers=bearer(owner["access_token"]),
            json={"is_primary": True},
        )

        assert response.status_code == 404

    async def test_uploading_to_one_listing_leaves_the_other_empty(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        first = await make_property(session, owner["user"]["id"])
        second = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], first)

        other = (await client.get(f"{PROPERTIES}/{second}")).json()["data"]

        assert other["thumbnail"] is None
        assert other["gallery"] == []
        assert other["images"] == []


class TestPropertyResponse:
    """The catalogue contract: ``thumbnail`` and ``gallery``."""

    async def test_a_listing_without_photographs_reports_none(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        """Null, not a stand-in: the client shows its own labelled artwork."""
        property_id = await make_property(session)

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]

        assert data["thumbnail"] is None
        assert data["gallery"] == []

    async def test_the_thumbnail_is_the_primary_image(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]

        assert data["thumbnail"] == image["url"]
        assert data["gallery"] == []

    async def test_the_gallery_holds_the_rest_in_order(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], property_id)
        second = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="kitchen.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]
        third = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="bedroom.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]

        assert data["gallery"] == [second["url"], third["url"]]

    async def test_the_summary_carries_the_thumbnail(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """A result list shows a lead image too, and reads it from the same place."""
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]

        page = (await client.get(f"{PROPERTIES}?q=3 Bedroom Apartment in F-11")).json()["data"]

        listed = [item for item in page if item["id"] == property_id]
        assert listed and listed[0]["thumbnail"] == image["url"]

    async def test_no_listing_carries_a_placeholder_url(self, client: AsyncClient) -> None:
        """The seeded catalogue used to point every listing at picsum.photos."""
        page = (await client.get(f"{PROPERTIES}?page_size=50")).json()["data"]

        assert page
        for item in page:
            assert "picsum" not in str(item["thumbnail"] or "")


class TestOrdering:
    """Primary, gallery and sort order."""

    async def test_promotion_moves_the_file_as_well(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any], media_root: Path
    ) -> None:
        """The folder records the role, so it must not be left saying otherwise."""
        property_id = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], property_id)
        gallery = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="kitchen.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]

        response = await client.patch(
            f"{PROPERTIES}/{property_id}/images/{gallery['id']}",
            headers=bearer(owner["access_token"]),
            json={"is_primary": True},
        )

        promoted = response.json()["data"]
        assert promoted["is_primary"] is True
        assert promoted["storage_key"].startswith(f"properties/{property_id}/primary/")
        assert (media_root / promoted["storage_key"]).read_bytes() == JPEG
        assert not (media_root / gallery["storage_key"]).exists()

    async def test_sort_order_decides_the_gallery(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], property_id)
        second = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="a.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]
        third = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="b.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]

        await client.patch(
            f"{PROPERTIES}/{property_id}/images/{third['id']}",
            headers=bearer(owner["access_token"]),
            json={"sort_order": 0},
        )

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]
        assert data["gallery"] == [third["url"], second["url"]]

    async def test_an_empty_update_is_rejected(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]

        response = await client.patch(
            f"{PROPERTIES}/{property_id}/images/{image['id']}",
            headers=bearer(owner["access_token"]),
            json={},
        )

        assert response.status_code == 422


class TestDeletion:
    """Removing a photograph takes the file with it."""

    async def test_the_record_and_the_file_both_go(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any], media_root: Path
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]

        response = await client.delete(
            f"{PROPERTIES}/{property_id}/images/{image['id']}",
            headers=bearer(owner["access_token"]),
        )

        assert response.status_code == 200
        assert not (media_root / image["storage_key"]).exists()
        listed = (await client.get(f"{PROPERTIES}/{property_id}/images")).json()["data"]
        assert listed == []

    async def test_the_listing_falls_back_to_no_imagery(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        image = (await upload(client, owner["access_token"], property_id)).json()["data"]

        await client.delete(
            f"{PROPERTIES}/{property_id}/images/{image['id']}",
            headers=bearer(owner["access_token"]),
        )

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]
        assert data["thumbnail"] is None
        assert data["gallery"] == []

    async def test_deleting_the_lead_promotes_the_next(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        """A listing that still holds photographs must not show none."""
        property_id = await make_property(session, owner["user"]["id"])
        lead = (await upload(client, owner["access_token"], property_id)).json()["data"]
        successor = (
            await upload(
                client,
                owner["access_token"],
                property_id,
                content=JPEG,
                filename="kitchen.jpg",
                content_type="image/jpeg",
            )
        ).json()["data"]

        await client.delete(
            f"{PROPERTIES}/{property_id}/images/{lead['id']}",
            headers=bearer(owner["access_token"]),
        )

        data = (await client.get(f"{PROPERTIES}/{property_id}")).json()["data"]
        assert data["thumbnail"] is not None
        assert data["images"][0]["id"] == successor["id"]
        assert data["gallery"] == []

    async def test_deleting_a_missing_image_is_a_404(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])

        response = await client.delete(
            f"{PROPERTIES}/{property_id}/images/{uuid.uuid4()}",
            headers=bearer(owner["access_token"]),
        )

        assert response.status_code == 404


class TestListing:
    """Reading a listing's photographs."""

    async def test_listing_is_public(
        self, client: AsyncClient, session: AsyncSession, owner: dict[str, Any]
    ) -> None:
        property_id = await make_property(session, owner["user"]["id"])
        await upload(client, owner["access_token"], property_id)

        response = await client.get(f"{PROPERTIES}/{property_id}/images")

        assert response.status_code == 200
        assert len(response.json()["data"]) == 1

    async def test_a_listing_with_no_images_answers_empty(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        property_id = await make_property(session)

        response = await client.get(f"{PROPERTIES}/{property_id}/images")

        assert response.status_code == 200
        assert response.json()["data"] == []

    async def test_a_missing_listing_answers_404(self, client: AsyncClient) -> None:
        response = await client.get(f"{PROPERTIES}/{uuid.uuid4()}/images")

        assert response.status_code == 404
