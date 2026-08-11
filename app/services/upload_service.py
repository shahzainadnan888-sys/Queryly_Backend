"""Validated local file uploads.

**Every file is identified by its bytes, never by what the client claims.** A
browser will happily send ``Content-Type: image/png`` for a shell script, and a
filename extension is just as forgeable. Each upload is sniffed against a table
of magic numbers and rejected if the leading bytes do not match a format this
endpoint accepts.

Filenames are generated server-side from a UUID. A client-supplied name never
reaches the filesystem, so ``../../etc/passwd`` is not a path traversal — it is
a string that gets recorded as ``original_filename`` and otherwise ignored.
"""

from __future__ import annotations

import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from fastapi import UploadFile

from app.common.enums import UploadKind
from app.core.config import Settings
from app.core.constants import (
    ALLOWED_ATTACHMENT_IMAGE_TYPES,
    ALLOWED_DOCUMENT_TYPES,
    ALLOWED_IMAGE_TYPES,
    ALLOWED_PROPERTY_IMAGE_TYPES,
    ATTACHMENT_FOLDER,
    AVATAR_FOLDER,
    DOCUMENT_MAGIC_NUMBERS,
    FILENAME_MAX_LENGTH,
    GENERATED_IMAGE_FOLDER,
    IMAGE_SNIFF_BYTES,
    PROPERTY_IMAGE_FOLDER,
    TEMPORARY_FOLDER,
    UPLOAD_CHUNK_SIZE,
)
from app.core.exceptions import (
    FileTooLargeError,
    InvalidImageError,
    UnsupportedFileTypeError,
)
from app.core.storage import FileStorage, StoredFile
from app.services.base import BaseService
from app.utils.images import sniff_image_type

#: Which folder each kind of upload is written to.
_FOLDERS: Final[dict[UploadKind, str]] = {
    UploadKind.AVATAR: AVATAR_FOLDER,
    UploadKind.ATTACHMENT: ATTACHMENT_FOLDER,
    UploadKind.GENERATED_IMAGE: GENERATED_IMAGE_FOLDER,
    UploadKind.PROPERTY_IMAGE: PROPERTY_IMAGE_FOLDER,
    UploadKind.TEMPORARY: TEMPORARY_FOLDER,
}

#: Which content types each kind accepts, mapped to the extension to store
#: under. An avatar takes a narrower set than an attachment: it is re-displayed
#: in a fixed frame, so an animated GIF has nothing to offer there.
_ACCEPTED: Final[dict[UploadKind, dict[str, str]]] = {
    UploadKind.AVATAR: ALLOWED_IMAGE_TYPES,
    UploadKind.ATTACHMENT: ALLOWED_ATTACHMENT_IMAGE_TYPES | ALLOWED_DOCUMENT_TYPES,
    UploadKind.GENERATED_IMAGE: ALLOWED_ATTACHMENT_IMAGE_TYPES,
    UploadKind.PROPERTY_IMAGE: ALLOWED_PROPERTY_IMAGE_TYPES,
    UploadKind.TEMPORARY: ALLOWED_ATTACHMENT_IMAGE_TYPES | ALLOWED_DOCUMENT_TYPES,
}

#: A plain-text file has no magic number to check — any byte sequence is valid
#: text — so it is accepted on the strength of decoding as UTF-8 instead.
_PLAIN_TEXT: Final[str] = "text/plain"


@dataclass(frozen=True, slots=True)
class UploadResult:
    """A file that has been validated and written to storage.

    Attributes:
        key: Storage key, e.g. ``attachments/6f1c….png``. This is what gets
            persisted; the URL is derived from it, so a backend change does not
            invalidate stored rows.
        url: Public URL of the file.
        filename: The name the client gave, sanitised for display only.
        content_type: Format identified from the bytes.
        size_bytes: Size of the stored file.
    """

    key: str
    url: str
    filename: str
    content_type: str
    size_bytes: int


def sanitise_filename(name: str | None) -> str:
    """Return a client-supplied filename that is safe to display.

    Reduced to its final path segment, stripped of control characters and
    truncated. The result is **only ever shown to a user** — it never reaches
    the filesystem, where the server-generated key is used instead — so this is
    display hygiene rather than the defence against traversal.

    Args:
        name: The name the client sent, if any.

    Returns:
        A safe display name, never empty.
    """
    if not name:
        return "upload"

    # Both separators are stripped: a Windows client sends backslashes, and
    # PurePosixPath would treat "..\\..\\x" as a single segment.
    candidate = PurePosixPath(name.replace("\\", "/")).name
    cleaned = "".join(
        character
        for character in unicodedata.normalize("NFKC", candidate)
        if character.isprintable() and character not in {"/", "\x00"}
    ).strip(" .")

    return cleaned[:FILENAME_MAX_LENGTH] or "upload"


class UploadService(BaseService):
    """Validates uploads and writes them to the configured storage backend."""

    def __init__(
        self,
        storage: FileStorage,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the storage backend files are written to.

        Args:
            storage: Where validated files are persisted.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(config=config)
        self.storage = storage

    async def upload(
        self,
        upload: UploadFile,
        *,
        kind: UploadKind,
        max_size_bytes: int | None = None,
        folder: str | None = None,
    ) -> UploadResult:
        """Validate an uploaded file and store it.

        Args:
            upload: The inbound file.
            kind: What the file is for, which decides the folder and the
                formats accepted.
            max_size_bytes: Override for the configured limit.
            folder: Folder to write to, overriding the one the kind implies.
                Used where files are filed per owning record rather than in one
                bucket — a property's photographs live under
                ``properties/{id}/`` — so the caller composes the path. **It is
                never client input**: a route derives it from a validated
                identifier, and the filename is still generated server-side.

        Returns:
            The stored file.

        Raises:
            FileTooLargeError: If the file exceeds the limit.
            InvalidImageError: If an image is empty or unreadable.
            UnsupportedFileTypeError: If the bytes are not a format this kind
                accepts.
        """
        limit = max_size_bytes or self.settings.MAX_UPLOAD_SIZE_BYTES
        content = await self._read(upload, limit=limit)
        content_type, extension = self._identify(content, kind=kind)

        stored: StoredFile = await self.storage.save(
            content,
            folder=folder or _FOLDERS[kind],
            extension=extension,
            content_type=content_type,
        )
        filename = sanitise_filename(upload.filename)

        self.log.info(
            "Stored a {} upload ({}, {} bytes) as {}",
            kind.value,
            content_type,
            stored.size_bytes,
            stored.key,
        )
        return UploadResult(
            key=stored.key,
            url=stored.url,
            filename=filename,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
        )

    async def store_bytes(
        self, content: bytes, *, kind: UploadKind, extension: str, content_type: str
    ) -> UploadResult:
        """Write bytes the service produced itself.

        Used for a generated image, which never passed through an upload and
        therefore has no client-supplied name to sanitise.

        Args:
            content: The bytes to store.
            kind: What the file is for.
            extension: Extension to store under, including the dot.
            content_type: MIME type of the content.

        Returns:
            The stored file.
        """
        stored = await self.storage.save(
            content, folder=_FOLDERS[kind], extension=extension, content_type=content_type
        )
        return UploadResult(
            key=stored.key,
            url=stored.url,
            filename=PurePosixPath(stored.key).name,
            content_type=stored.content_type,
            size_bytes=stored.size_bytes,
        )

    async def delete(self, key: str) -> bool:
        """Remove a stored file.

        Args:
            key: Storage key to remove.

        Returns:
            ``True`` when a file was removed.
        """
        removed = await self.storage.delete(key)
        if removed:
            self.log.info("Removed the stored file {}", key)
        return removed

    async def move(self, key: str, *, folder: str) -> str | None:
        """Re-file a stored object under a different folder.

        Args:
            key: Storage key to move.
            folder: Folder to move it into.

        Returns:
            The new key, or ``None`` when nothing was moved.
        """
        moved = await self.storage.move(key, folder=folder)
        if moved:
            self.log.info("Re-filed {} as {}", key, moved)
        return moved

    def url_for(self, key: str | None) -> str | None:
        """Return the public URL of a storage key."""
        return self.storage.url_for(key)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _read(self, upload: UploadFile, *, limit: int) -> bytes:
        """Read an upload into memory, refusing anything over the limit.

        Read in chunks and checked as it goes, so an oversized file is refused
        after one chunk rather than after it has all been buffered. A client
        that lies about ``Content-Length`` gains nothing.

        Args:
            upload: The inbound file.
            limit: Largest accepted size in bytes.

        Returns:
            The complete file.

        Raises:
            FileTooLargeError: If the file exceeds the limit.
            InvalidImageError: If the file is empty.
        """
        chunks: list[bytes] = []
        total = 0

        while chunk := await upload.read(UPLOAD_CHUNK_SIZE):
            total += len(chunk)
            if total > limit:
                raise FileTooLargeError(
                    f"The file must be at most {self.settings.max_upload_size_mb} MB.",
                    details={"max_size_bytes": limit},
                )
            chunks.append(chunk)

        if not total:
            raise InvalidImageError("The uploaded file is empty.")
        return b"".join(chunks)

    def _identify(self, content: bytes, *, kind: UploadKind) -> tuple[str, str]:
        """Determine a file's format from its bytes.

        Args:
            content: The complete file.
            kind: What the file is for, which decides what is accepted.

        Returns:
            The identified content type and the extension to store it under.

        Raises:
            UnsupportedFileTypeError: If the bytes match no accepted format.
        """
        accepted = _ACCEPTED[kind]

        detected = sniff_image_type(content[:IMAGE_SNIFF_BYTES])
        if detected is None:
            detected = self._sniff_document(content)
        if detected is None and _PLAIN_TEXT in accepted and self._is_text(content):
            detected = _PLAIN_TEXT

        if detected is None or detected not in accepted:
            raise UnsupportedFileTypeError(
                "This file type is not supported here.",
                details={
                    "allowed_types": sorted(accepted),
                    "detected_type": detected,
                },
            )
        return detected, accepted[detected]

    @staticmethod
    def _sniff_document(content: bytes) -> str | None:
        """Return the document type of ``content``, or ``None``."""
        for signature, content_type in DOCUMENT_MAGIC_NUMBERS:
            if content.startswith(signature):
                return content_type
        return None

    @staticmethod
    def _is_text(content: bytes) -> bool:
        """Return whether ``content`` is plausibly UTF-8 text.

        A NUL byte is the giveaway: valid text does not contain one, and a
        binary file that happens to decode is rare enough that rejecting it is
        the safer trade.
        """
        if b"\x00" in content:
            return False
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True


def unique_object_name(extension: str) -> str:
    """Return a collision-free filename with the given extension.

    Args:
        extension: Extension including the dot.

    Returns:
        A name such as ``6f1c9a2e1f4b4a2c9c3d8b7a5e2f1d90.png``.
    """
    return f"{uuid.uuid4().hex}{extension}"


__all__ = ["UploadResult", "UploadService", "sanitise_filename", "unique_object_name"]
