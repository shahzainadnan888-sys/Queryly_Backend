"""Tests for property-image storage keys, ordering and the seeded catalogue.

These exercise the pieces that need neither a database nor a running
application: how a photograph's storage key is composed, how a listing derives
``thumbnail`` and ``gallery`` from its images, and that the seed data carries no
placeholder imagery. The API surface is covered by
``tests/test_property_images_api.py``, which needs PostgreSQL.
"""

from __future__ import annotations

import uuid
from dataclasses import fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.common.enums import UploadKind
from app.core.config import get_settings
from app.core.constants import (
    ALLOWED_PROPERTY_IMAGE_TYPES,
    PROPERTY_IMAGE_FOLDER,
)
from app.core.storage import LocalFileStorage, absolute_url, public_url
from app.data.properties import PropertySeed, property_seeds
from app.models.property import Property
from app.models.property_image import PropertyImage
from app.services.property_image_service import storage_folder
from app.services.upload_service import _ACCEPTED, _FOLDERS

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 12 + b"payload"

_EPOCH = datetime(2026, 8, 11, 12, 0, 0)


def image(**overrides: Any) -> PropertyImage:
    """Build a transient photograph row for ordering assertions."""
    defaults: dict[str, Any] = {
        "id": uuid.uuid4(),
        "property_id": uuid.uuid4(),
        "storage_key": f"properties/x/gallery/{uuid.uuid4().hex}.jpg",
        "is_primary": False,
        "sort_order": 0,
        "content_type": "image/jpeg",
        "size_bytes": len(PNG),
        "created_at": _EPOCH,
        "updated_at": _EPOCH,
    }
    return PropertyImage(**(defaults | overrides))


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    """Return storage rooted in a throwaway directory."""
    config = get_settings().model_copy(
        update={"MEDIA_ROOT": tmp_path, "MEDIA_URL_PREFIX": "/media"}
    )
    return LocalFileStorage(config)


class TestStorageFolder:
    """A photograph is filed under the listing it belongs to."""

    def test_the_folder_is_scoped_to_the_property(self) -> None:
        property_id = uuid.uuid4()

        folder = storage_folder(property_id, primary=False)

        assert folder == f"{PROPERTY_IMAGE_FOLDER}/{property_id}/gallery"

    def test_a_primary_image_is_filed_separately(self) -> None:
        property_id = uuid.uuid4()

        assert storage_folder(property_id, primary=True).endswith("/primary")

    def test_two_properties_never_share_a_folder(self) -> None:
        """The listing's identifier is what separates one set of media from another."""
        first, second = uuid.uuid4(), uuid.uuid4()

        assert storage_folder(first, primary=True) != storage_folder(second, primary=True)

    def test_the_folder_carries_no_traversal(self) -> None:
        """The only variable part is a UUID, which cannot hold a separator."""
        folder = storage_folder(uuid.uuid4(), primary=False)

        assert ".." not in folder
        assert folder.count("/") == 2


class TestUploadKind:
    """A property photograph is a first-class kind of upload."""

    def test_it_has_a_folder(self) -> None:
        assert _FOLDERS[UploadKind.PROPERTY_IMAGE] == PROPERTY_IMAGE_FOLDER

    def test_it_accepts_photographs_only(self) -> None:
        accepted = _ACCEPTED[UploadKind.PROPERTY_IMAGE]

        assert accepted == ALLOWED_PROPERTY_IMAGE_TYPES
        assert set(accepted) == {"image/jpeg", "image/png", "image/webp"}

    def test_it_refuses_documents_and_animations(self) -> None:
        """A listing card shows a photograph; a PDF or a GIF is not one."""
        accepted = _ACCEPTED[UploadKind.PROPERTY_IMAGE]

        assert "application/pdf" not in accepted
        assert "image/gif" not in accepted


class TestDerivedImagery:
    """``thumbnail`` and ``gallery`` are read off the image rows."""

    def test_a_listing_without_images_has_none(self) -> None:
        listing = Property()

        assert listing.thumbnail is None
        assert listing.gallery == []

    def test_the_primary_becomes_the_thumbnail(self) -> None:
        listing = Property()
        lead = image(is_primary=True, storage_key="properties/a/primary/lead.jpg")
        listing.images.append(lead)

        assert listing.thumbnail == "/media/properties/a/primary/lead.jpg"
        assert listing.gallery == []

    def test_the_rest_become_the_gallery_in_order(self) -> None:
        listing = Property()
        listing.images.extend(
            [
                image(sort_order=2, storage_key="properties/a/gallery/third.jpg"),
                image(is_primary=True, storage_key="properties/a/primary/lead.jpg"),
                image(sort_order=1, storage_key="properties/a/gallery/second.jpg"),
            ]
        )

        assert listing.thumbnail == "/media/properties/a/primary/lead.jpg"
        assert listing.gallery == [
            "/media/properties/a/gallery/second.jpg",
            "/media/properties/a/gallery/third.jpg",
        ]

    def test_ties_are_broken_deterministically(self) -> None:
        """Two images at the same position must still order the same way twice."""
        listing = Property()
        older = image(sort_order=0, created_at=_EPOCH, storage_key="properties/a/gallery/x.jpg")
        newer = image(
            sort_order=0,
            created_at=_EPOCH + timedelta(minutes=5),
            storage_key="properties/a/gallery/y.jpg",
        )
        listing.images.extend([newer, older])

        assert listing.gallery == [
            "/media/properties/a/gallery/x.jpg",
            "/media/properties/a/gallery/y.jpg",
        ]

    def test_the_url_is_derived_from_the_key(self) -> None:
        stored = image(storage_key="properties/a/gallery/z.png")

        assert stored.url == public_url("properties/a/gallery/z.png")


class TestAbsoluteUrl:
    """A media path embedded in an email has to resolve away from this origin."""

    def test_a_relative_path_is_absolutised(self) -> None:
        config = get_settings().model_copy(update={"PUBLIC_BASE_URL": "https://api.queryly.dev"})

        assert (
            absolute_url("/media/properties/a/primary/x.jpg", config)
            == "https://api.queryly.dev/media/properties/a/primary/x.jpg"
        )

    def test_an_absolute_url_is_left_alone(self) -> None:
        """An object store returns its own absolute URLs; do not prefix those."""
        config = get_settings().model_copy(update={"PUBLIC_BASE_URL": "https://api.queryly.dev"})

        assert absolute_url("https://cdn.example/x.jpg", config) == "https://cdn.example/x.jpg"

    def test_nothing_stays_nothing(self) -> None:
        assert absolute_url(None) is None
        assert absolute_url("") is None


class TestStorageMove:
    """Promotion re-files the object rather than leaving the path lying."""

    async def test_move_relocates_the_file(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(
            PNG, folder="properties/a/gallery", extension=".png", content_type="image/png"
        )

        moved = await storage.move(stored.key, folder="properties/a/primary")

        assert moved is not None
        assert moved.startswith("properties/a/primary/")
        assert (storage.root / moved).read_bytes() == PNG
        assert not (storage.root / stored.key).exists()

    async def test_move_keeps_the_object_name(self, storage: LocalFileStorage) -> None:
        """Only the folder — the role — changes; the file keeps its identity."""
        stored = await storage.save(
            PNG, folder="properties/a/gallery", extension=".png", content_type="image/png"
        )

        moved = await storage.move(stored.key, folder="properties/a/primary")

        assert Path(moved or "").name == Path(stored.key).name

    async def test_moving_a_missing_file_reports_nothing(self, storage: LocalFileStorage) -> None:
        assert await storage.move("properties/a/gallery/gone.png", folder="x") is None
        assert await storage.move("", folder="x") is None

    async def test_traversal_is_refused(self, storage: LocalFileStorage) -> None:
        """A key that climbs out of the media root moves nothing."""
        outside = storage.root.parent / "secret.txt"
        outside.write_text("secret")

        assert await storage.move("../secret.txt", folder="properties/a/primary") is None
        assert outside.exists()


class TestSeededCatalogue:
    """The seed carries no imagery at all, placeholder or otherwise."""

    def test_no_seed_carries_an_image_url(self) -> None:
        seeds = property_seeds()

        assert seeds
        assert not hasattr(seeds[0], "thumbnail")
        assert not hasattr(seeds[0], "gallery")

    def test_no_seed_mentions_a_placeholder_service(self) -> None:
        """The catalogue used to point every listing at picsum.photos."""
        blob = " ".join(
            str(getattr(seed, field.name)) for seed in property_seeds() for field in fields(seed)
        )

        assert "picsum" not in blob.lower()
        assert "placeholder" not in blob.lower()

    def test_the_seed_shape_has_no_image_fields(self) -> None:
        assert "thumbnail" not in PropertySeed.__annotations__
        assert "gallery" not in PropertySeed.__annotations__

    def test_the_catalogue_is_still_deterministic(self) -> None:
        """Removing the imagery must not have disturbed the fixed seed."""
        first, second = property_seeds(), property_seeds()

        assert [seed.title for seed in first] == [seed.title for seed in second]
        assert [seed.price for seed in first] == [seed.price for seed in second]
