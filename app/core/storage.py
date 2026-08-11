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
from pathlib import Path, PurePosixPath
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


def public_url(key: str | None, config: Settings | None = None) -> str | None:
    """Return the URL a storage key is served from.

    Deriving a URL is pure string work, so it is available as a function as
    well as through a backend: a model that holds a key can render its URL
    without a storage instance — and therefore without touching the
    filesystem — which is what lets ``Property.thumbnail`` stay a plain
    attribute read.

    Args:
        key: Storage key, or ``None``.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The public URL, or ``None`` when there is no key.
    """
    if not key:
        return None
    prefix = (config or settings).MEDIA_URL_PREFIX
    return f"{prefix}/{key.lstrip('/')}"


def absolute_url(url: str | None, config: Settings | None = None) -> str | None:
    """Return ``url`` made absolute against this deployment's public origin.

    A media path is relative because that is what a browser on the same origin
    wants. A mail client is not on the same origin and has no way to resolve
    one, so anything embedded in an email has to go through here. A URL that is
    already absolute — as an object store's would be — is returned unchanged.

    Args:
        url: Relative or absolute URL, or ``None``.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        An absolute URL, or ``None`` when there was nothing to absolutise.
    """
    if not url:
        return None
    if url.startswith(("http://", "https://")):
        return url
    return f"{(config or settings).PUBLIC_BASE_URL}/{url.lstrip('/')}"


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

    async def move(self, key: str, *, folder: str) -> str | None:
        """Re-file a stored object under ``folder``, returning its new key."""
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

    async def move(self, key: str, *, folder: str) -> str | None:
        """Re-file a stored object under a different folder.

        The basename is kept, so the object's identity survives the move and
        only the folder — which is what records the file's *role* — changes. A
        local move is a rename; an object store would copy and delete.

        Args:
            key: Key returned by :meth:`save`.
            folder: Logical folder to move the object into.

        Returns:
            The new key, or ``None`` when the source does not exist or either
            key would escape the media root.
        """
        if not key:
            return None
        destination_key = f"{folder.strip('/')}/{PurePosixPath(key).name}"
        if destination_key == key:
            return key

        try:
            source = self._resolve(key)
            destination = self._resolve(destination_key)
        except QuerylyError:
            log.warning("Refused to move a key pointing outside the media root: {}", key)
            return None

        if not source.is_file():
            return None
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)

        log.info("Moved stored file {} to {}", key, destination_key)
        return destination_key

    def url_for(self, key: str | None) -> str | None:
        """Return the public URL for a key.

        Args:
            key: Storage key, or ``None``.

        Returns:
            The URL the file is served from, or ``None`` when no key is set.
        """
        return public_url(key, self._settings)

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


__all__ = [
    "FileStorage",
    "LocalFileStorage",
    "StoredFile",
    "absolute_url",
    "get_storage",
    "public_url",
]
