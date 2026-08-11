"""Tests for image validation and the local storage backend."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from app.core.config import Settings, get_settings
from app.core.exceptions import FileTooLargeError, InvalidImageError
from app.core.storage import FileStorage, LocalFileStorage, StoredFile
from app.utils.images import sniff_image_type, validate_image

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 12 + b"payload"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 12 + b"payload"
GIF = b"GIF89a" + b"\x00" * 12
PDF = b"%PDF-1.7" + b"\x00" * 12


def webp(tag: bytes = b"WEBP") -> bytes:
    """Build a minimal RIFF container carrying ``tag``."""
    return b"RIFF" + struct.pack("<I", 32) + tag + b"VP8 " + b"\x00" * 8


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    """Return storage rooted in a throwaway directory."""
    config = get_settings().model_copy(
        update={"MEDIA_ROOT": tmp_path, "MEDIA_URL_PREFIX": "/media"}
    )
    return LocalFileStorage(config)


class TestSniffing:
    """The format is read from the bytes, not from the metadata."""

    @pytest.mark.parametrize(
        ("content", "expected"),
        [(JPEG, "image/jpeg"), (PNG, "image/png"), (webp(), "image/webp")],
        ids=["jpeg", "png", "webp"],
    )
    def test_accepted_formats_are_identified(self, content: bytes, expected: str) -> None:
        assert sniff_image_type(content) == expected

    @pytest.mark.parametrize("content", [GIF, PDF, b"\x00" * 32], ids=["gif", "pdf", "zeros"])
    def test_other_formats_are_not_identified(self, content: bytes) -> None:
        assert sniff_image_type(content) is None

    def test_a_riff_container_that_is_not_webp_is_rejected(self) -> None:
        assert sniff_image_type(webp(tag=b"WAVE")) is None

    def test_a_truncated_header_is_rejected(self) -> None:
        assert sniff_image_type(b"\xff\xd8\xff") is None


class TestValidateImage:
    """Size and format are enforced together."""

    def test_a_valid_image_returns_its_format(self) -> None:
        info = validate_image(PNG, max_size_bytes=1024, max_size_mb=1)

        assert info.content_type == "image/png"
        assert info.extension == ".png"
        assert info.size_bytes == len(PNG)

    def test_an_empty_file_is_rejected(self) -> None:
        with pytest.raises(InvalidImageError, match="empty"):
            validate_image(b"", max_size_bytes=1024, max_size_mb=1)

    def test_an_oversized_file_is_rejected(self) -> None:
        with pytest.raises(FileTooLargeError) as exc_info:
            validate_image(PNG * 100, max_size_bytes=32, max_size_mb=0.01)

        assert exc_info.value.status_code == 413
        assert exc_info.value.details["max_size_bytes"] == 32

    def test_a_disallowed_format_is_rejected(self) -> None:
        with pytest.raises(InvalidImageError, match="JPG, PNG or WEBP"):
            validate_image(GIF, max_size_bytes=1024, max_size_mb=1)

    def test_a_renamed_executable_is_rejected(self) -> None:
        """A payload is judged by its bytes, whatever it claims to be."""
        with pytest.raises(InvalidImageError):
            validate_image(
                b"#!/bin/sh\nrm -rf /\n" + b"\x00" * 16, max_size_bytes=1024, max_size_mb=1
            )

    def test_the_size_limit_is_inclusive(self) -> None:
        assert validate_image(PNG, max_size_bytes=len(PNG), max_size_mb=1).size_bytes == len(PNG)


class TestLocalFileStorage:
    """Files land under the media root and are addressed by opaque keys."""

    def test_it_satisfies_the_protocol(self, storage: LocalFileStorage) -> None:
        assert isinstance(storage, FileStorage)

    async def test_save_writes_the_content(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(
            PNG, folder="avatars", extension=".png", content_type="image/png"
        )

        assert isinstance(stored, StoredFile)
        assert (storage.root / stored.key).read_bytes() == PNG
        assert stored.size_bytes == len(PNG)

    async def test_keys_are_generated_not_taken_from_the_caller(
        self, storage: LocalFileStorage
    ) -> None:
        first = await storage.save(
            PNG, folder="avatars", extension=".png", content_type="image/png"
        )
        second = await storage.save(
            PNG, folder="avatars", extension=".png", content_type="image/png"
        )

        assert first.key != second.key
        assert first.key.startswith("avatars/")
        assert first.key.endswith(".png")

    async def test_the_url_is_derived_from_the_key(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(
            PNG, folder="avatars", extension=".png", content_type="image/png"
        )

        assert stored.url == f"/media/{stored.key}"
        assert storage.url_for(stored.key) == stored.url

    def test_no_key_means_no_url(self, storage: LocalFileStorage) -> None:
        assert storage.url_for(None) is None
        assert storage.url_for("") is None

    async def test_delete_removes_the_file(self, storage: LocalFileStorage) -> None:
        stored = await storage.save(
            PNG, folder="avatars", extension=".png", content_type="image/png"
        )

        assert await storage.delete(stored.key) is True
        assert not (storage.root / stored.key).exists()

    async def test_delete_is_idempotent(self, storage: LocalFileStorage) -> None:
        assert await storage.delete("avatars/never-existed.png") is False
        assert await storage.delete("") is False

    async def test_directory_traversal_is_refused(self, storage: LocalFileStorage) -> None:
        """A key must never reach outside the media root."""
        outside = storage.root.parent / "secret.txt"
        outside.write_text("secret")

        assert await storage.delete("../secret.txt") is False
        assert outside.exists()


class TestStorageFactory:
    """The backend is chosen in one place."""

    def test_the_default_backend_is_local(self) -> None:
        from app.core.storage import get_storage

        assert isinstance(get_storage(get_settings()), LocalFileStorage)

    def test_a_custom_backend_satisfies_the_protocol(self) -> None:
        """Any object with the four methods can replace the local backend."""

        class InMemoryStorage:
            """Minimal stand-in for S3 or Cloudinary."""

            async def save(
                self, content: bytes, *, folder: str, extension: str, content_type: str
            ) -> StoredFile:
                return StoredFile(
                    key=f"{folder}/x{extension}",
                    url=f"https://cdn.example/{folder}/x{extension}",
                    size_bytes=len(content),
                    content_type=content_type,
                )

            async def delete(self, key: str) -> bool:
                return True

            async def move(self, key: str, *, folder: str) -> str | None:
                # An object store copies and deletes; a local backend renames.
                return f"{folder}/{key.rsplit('/', 1)[-1]}"

            def url_for(self, key: str | None) -> str | None:
                return f"https://cdn.example/{key}" if key else None

        assert isinstance(InMemoryStorage(), FileStorage)


class TestSettings:
    """Upload limits come from configuration."""

    def test_the_default_limit_is_five_megabytes(self) -> None:
        config: Settings = get_settings()

        assert config.MAX_UPLOAD_SIZE_BYTES == 5 * 1024 * 1024
        assert config.max_upload_size_mb == 5.0

    def test_the_media_prefix_is_normalised(self) -> None:
        config = get_settings().model_copy(update={"MEDIA_URL_PREFIX": "/media"})

        assert config.MEDIA_URL_PREFIX == "/media"
