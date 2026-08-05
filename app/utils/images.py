"""Validation of uploaded images.

The declared ``Content-Type`` and the filename are both client-controlled, so
neither decides what a file is: the format is read from the leading bytes, and
the stored extension is derived from that.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.core.constants import (
    ALLOWED_IMAGE_TYPES,
    IMAGE_MAGIC_NUMBERS,
    IMAGE_SNIFF_BYTES,
)
from app.core.exceptions import FileTooLargeError, InvalidImageError

#: WEBP files begin with ``RIFF`` followed by the size and the ``WEBP`` tag.
_WEBP_TAG_OFFSET: Final[int] = 8
_WEBP_TAG: Final[bytes] = b"WEBP"


@dataclass(frozen=True, slots=True)
class ImageInfo:
    """The identified format of an uploaded image.

    Attributes:
        content_type: MIME type determined from the file's bytes.
        extension: Extension to store the file under, including the dot.
        size_bytes: Size of the uploaded content.
    """

    content_type: str
    extension: str
    size_bytes: int


def sniff_image_type(content: bytes) -> str | None:
    """Return the MIME type of ``content``, or ``None`` when unrecognised.

    Args:
        content: The first bytes of the file; at least
            :data:`~app.core.constants.IMAGE_SNIFF_BYTES` are needed.

    Returns:
        The detected MIME type, or ``None`` for anything not accepted.
    """
    if len(content) < IMAGE_SNIFF_BYTES:
        return None

    for signature, content_type in IMAGE_MAGIC_NUMBERS:
        if not content.startswith(signature):
            continue
        # "RIFF" alone covers WAV and AVI too, so confirm the WEBP tag.
        is_riff_but_not_webp = (
            content_type == "image/webp"
            and content[_WEBP_TAG_OFFSET : _WEBP_TAG_OFFSET + 4] != _WEBP_TAG
        )
        if is_riff_but_not_webp:
            continue
        return content_type
    return None


def validate_image(content: bytes, *, max_size_bytes: int, max_size_mb: float) -> ImageInfo:
    """Validate an uploaded image and return its identified format.

    Args:
        content: The complete uploaded file.
        max_size_bytes: Largest accepted size.
        max_size_mb: The same limit in megabytes, used in the error message.

    Returns:
        The detected content type, the extension to store it under and its size.

    Raises:
        InvalidImageError: If the file is empty or is not a JPEG, PNG or WEBP.
        FileTooLargeError: If the file exceeds the size limit.
    """
    if not content:
        raise InvalidImageError("The uploaded file is empty.")
    if len(content) > max_size_bytes:
        raise FileTooLargeError(
            f"The image must be at most {max_size_mb} MB.",
            details={"max_size_bytes": max_size_bytes, "size_bytes": len(content)},
        )

    content_type = sniff_image_type(content)
    if content_type is None:
        raise InvalidImageError(
            "The uploaded file is not a JPG, PNG or WEBP image.",
            details={"allowed_types": sorted(ALLOWED_IMAGE_TYPES)},
        )

    return ImageInfo(
        content_type=content_type,
        extension=ALLOWED_IMAGE_TYPES[content_type],
        size_bytes=len(content),
    )


__all__ = ["ImageInfo", "sniff_image_type", "validate_image"]
