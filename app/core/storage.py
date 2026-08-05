"""File storage abstraction.

Business logic depends on the :class:`FileStorage` protocol and on opaque
storage *keys*, never on paths or URLs. Swapping the local backend for S3 or
Cloudinary later means adding a class that implements the protocol and changing
one factory — no service, repository or route has to be touched, and the values
already written to the database stay valid.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from app.core.config import Settings, settings
from app.core.exceptions import QuerylyError
from app.core.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class StoredFile:
    """A file that has been written to storage.

    Attributes:
        key: Backend-agnostic identifier, e.g. ``avatars/6f1c….png``. This is
            what gets persisted, so the database never holds a URL that a
            backend change would invalidate.
        url: Publicly reachable location of the file.
        size_bytes: Size of the stored content.
        content_type: MIME type the content was identified as.
    """

    key: str
    url: str
    size_bytes: int
    content_type: str


@runtime_checkable
class FileStorage(Protocol):
    """Where uploaded files live."""

    async def save(
        self, content: bytes, *, folder: str, extension: str, content_type: str
    ) -> StoredFile:
        """Persist ``content`` and return its storage record."""
        ...

    async def delete(self, key: str) -> bool:
        """Remove a stored file, returning whether anything was removed."""
        ...

    def url_for(self, key: str | None) -> str | None:
        """Return the public URL of a key, or ``None`` when there is no key."""
        ...


class LocalFileStorage:
    """Stores files on the local filesystem under a served media directory.

    Suitable for development and single-node deployments. Keys are generated
    server-side from a UUID, so a client-supplied filename never influences the
    path written to.
    """

    def __init__(self, config: Settings | None = None) -> None:
        """Create the storage root if needed.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings
        self._root = self._settings.MEDIA_ROOT
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Directory every stored file lives under."""
        return self._root

    async def save(
        self, content: bytes, *, folder: str, extension: str, content_type: str
    ) -> StoredFile:
        """Write ``content`` to a new file and return its storage record.

        Args:
            content: Bytes to store.
            folder: Logical folder, e.g. ``avatars``.
            extension: File extension including the leading dot.
            content_type: MIME type the content was identified as.

        Returns:
            The stored file's key, URL, size and type.
        """
        key = f"{folder.strip('/')}/{uuid.uuid4().hex}{extension}"
        destination = self._resolve(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)

        log.info("Stored {} ({} bytes) locally", key, len(content))
        return StoredFile(
            key=key, url=self.url_for(key) or "", size_bytes=len(content), content_type=content_type
        )

    async def delete(self, key: str) -> bool:
        """Delete a stored file.

        Args:
            key: Key returned by :meth:`save`.

        Returns:
            ``True`` when a file was removed, ``False`` when it was already
            gone. A missing file is not an error: deletion is idempotent.
        """
        if not key:
            return False
        try:
            path = self._resolve(key)
        except QuerylyError:
            log.warning("Refused to delete a key pointing outside the media root: {}", key)
            return False

        if not path.is_file():
            return False
        path.unlink()
        log.info("Deleted stored file {}", key)
        return True

    def url_for(self, key: str | None) -> str | None:
        """Return the public URL for a key.

        Args:
            key: Storage key, or ``None``.

        Returns:
            The URL the file is served from, or ``None`` when no key is set.
        """
        if not key:
            return None
        return f"{self._settings.MEDIA_URL_PREFIX}/{key.lstrip('/')}"

    def _resolve(self, key: str) -> Path:
        """Return the filesystem path for a key, refusing directory traversal.

        Args:
            key: Storage key.

        Returns:
            The absolute path the key maps to.

        Raises:
            QuerylyError: If the key escapes the media root.
        """
        candidate = (self._root / key.lstrip("/")).resolve()
        if not candidate.is_relative_to(self._root.resolve()):
            raise QuerylyError(f"Storage key '{key}' escapes the media root.")
        return candidate


def get_storage(config: Settings | None = None) -> FileStorage:
    """Return the storage backend configured for this deployment.

    Adding S3 or Cloudinary means implementing :class:`FileStorage` and
    branching here on a setting; nothing above this line changes.

    Args:
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The active storage backend.
    """
    return LocalFileStorage(config)


__all__ = ["FileStorage", "LocalFileStorage", "StoredFile", "get_storage"]
