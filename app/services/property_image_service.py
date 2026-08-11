"""Photographs attached to a property listing.

Three rules run through everything here.

**A photograph belongs to one listing.** Its storage key is composed from the
listing's identifier, so the file lands under ``properties/{property_id}/`` and
nowhere else, and every read is scoped by ``property_id``. Property A cannot be
handed Property B's picture by guessing an image identifier: the lookup filters
on both.

**Only whoever manages the listing may change its pictures.** That is the
account named in ``owner_user_id``, or an administrator. An unclaimed catalogue
listing has no owner, so only an administrator can act on it — the safe default,
because "nobody owns it" must not read as "anybody may edit it".

**The bytes decide what a file is.** Validation runs through the same sniffing
:class:`~app.services.upload_service.UploadService` applies to every other
upload, so a shell script called ``kitchen.jpg`` and served as ``image/jpeg`` is
still rejected.
"""

from __future__ import annotations

import uuid

from fastapi import UploadFile

from app.common.enums import UploadKind
from app.core.config import Settings
from app.core.constants import (
    MAX_PROPERTY_IMAGE_SIZE_BYTES,
    MAX_PROPERTY_IMAGES,
    PROPERTY_GALLERY_SUBFOLDER,
    PROPERTY_IMAGE_FOLDER,
    PROPERTY_PRIMARY_SUBFOLDER,
)
from app.core.exceptions import (
    ForbiddenError,
    PropertyImageLimitError,
    PropertyImageNotFoundError,
    PropertyNotFoundError,
)
from app.models.property import Property
from app.models.property_image import PropertyImage
from app.models.user import User
from app.repositories.property_image_repository import PropertyImageRepository
from app.repositories.property_repository import PropertyRepository
from app.services.base import BaseService
from app.services.upload_service import UploadService


def storage_folder(property_id: uuid.UUID, *, primary: bool) -> str:
    """Return the folder a listing's photograph is filed under.

    The folder records the image's *role*, so a promotion moves the file as
    well as flipping the flag and the layout never contradicts the database::

        properties/{property_id}/primary/{uuid}.jpg
        properties/{property_id}/gallery/{uuid}.jpg

    Args:
        property_id: Listing the photograph belongs to.
        primary: Whether it is the lead image.

    Returns:
        The folder, relative to the storage root.
    """
    role = PROPERTY_PRIMARY_SUBFOLDER if primary else PROPERTY_GALLERY_SUBFOLDER
    # Interpolating a UUID, never a string from the request: there is no
    # separator or traversal sequence a UUID can carry.
    return f"{PROPERTY_IMAGE_FOLDER}/{property_id}/{role}"


class PropertyImageService(BaseService):
    """Uploads, orders and removes the photographs of a listing."""

    def __init__(
        self,
        images: PropertyImageRepository,
        properties: PropertyRepository,
        uploads: UploadService,
        *,
        config: Settings | None = None,
    ) -> None:
        """Bind the repositories and the upload pipeline.

        Args:
            images: Photograph repository.
            properties: Catalogue repository, used to resolve and authorise.
            uploads: Validates bytes and writes them to storage.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=images.session, config=config)
        self.images = images
        self.properties = properties
        self.uploads = uploads

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def list_images(self, property_id: uuid.UUID) -> list[PropertyImage]:
        """Return a listing's photographs in display order.

        Args:
            property_id: Listing to read.

        Returns:
            The primary image first, then the gallery.

        Raises:
            PropertyNotFoundError: If no listing carries that identifier.
        """
        await self._require_property(property_id)
        return list(await self.images.list_for_property(property_id))

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    async def add_image(
        self,
        property_id: uuid.UUID,
        upload: UploadFile,
        *,
        actor: User,
        is_primary: bool = False,
        alt_text: str | None = None,
    ) -> PropertyImage:
        """Validate a photograph, store it and record it against the listing.

        The file is written before the row is created, and the row is what the
        response is built from: a write that fails leaves no record pointing at
        a file that is not there.

        Args:
            property_id: Listing to attach the photograph to.
            upload: The inbound file.
            actor: Account making the request.
            is_primary: Whether it becomes the lead image, replacing any
                existing one — which is demoted to the gallery, not deleted.
            alt_text: Short description of what the photograph shows.

        Returns:
            The stored photograph.

        Raises:
            PropertyNotFoundError: If no listing carries that identifier.
            ForbiddenError: If the actor does not manage the listing.
            PropertyImageLimitError: If the listing is already full.
            FileTooLargeError: If the file exceeds the limit.
            UnsupportedFileTypeError: If the bytes are not an accepted image.
        """
        listing = await self._require_property(property_id)
        self._require_manager(listing, actor)

        held = await self.images.count_for_property(property_id)
        if held >= MAX_PROPERTY_IMAGES:
            raise PropertyImageLimitError(
                f"A property may hold at most {MAX_PROPERTY_IMAGES} images.",
                details={"maximum": MAX_PROPERTY_IMAGES, "held": held},
            )

        # The first photograph leads the listing whatever the caller asked for:
        # a property whose only picture sits in the gallery would render with
        # the "no photograph" fallback while plainly having one.
        primary = is_primary or held == 0

        result = await self.uploads.upload(
            upload,
            kind=UploadKind.PROPERTY_IMAGE,
            max_size_bytes=self._size_limit,
            folder=storage_folder(property_id, primary=primary),
        )

        if primary:
            await self.images.clear_primary(property_id)

        image = await self.images.create(
            property_id=property_id,
            storage_key=result.key,
            is_primary=primary,
            sort_order=0 if primary else await self.images.next_sort_order(property_id),
            content_type=result.content_type,
            size_bytes=result.size_bytes,
            original_filename=result.filename,
            alt_text=alt_text,
        )
        self._invalidate(listing)
        self.log.info(
            "Stored image {} for property {} ({}, primary={})",
            image.id,
            property_id,
            result.key,
            primary,
        )
        return image

    async def update_image(
        self,
        property_id: uuid.UUID,
        image_id: uuid.UUID,
        *,
        actor: User,
        is_primary: bool | None = None,
        sort_order: int | None = None,
        alt_text: str | None = None,
    ) -> PropertyImage:
        """Change a photograph's role, position or description.

        Promoting relocates the file into ``primary/`` and demotes whatever led
        the listing before, so the layout and the database agree.

        Args:
            property_id: Listing the photograph belongs to.
            image_id: Photograph to change.
            actor: Account making the request.
            is_primary: Promote to lead image when true; demote when false.
            sort_order: New position within the gallery.
            alt_text: Replacement description.

        Returns:
            The updated photograph.

        Raises:
            PropertyNotFoundError: If no listing carries that identifier.
            PropertyImageNotFoundError: If the photograph is not filed under it.
            ForbiddenError: If the actor does not manage the listing.
        """
        listing = await self._require_property(property_id)
        self._require_manager(listing, actor)
        image = await self._require_image(image_id, property_id)

        values: dict[str, object] = {}
        if alt_text is not None:
            values["alt_text"] = alt_text
        if sort_order is not None:
            values["sort_order"] = sort_order

        if is_primary is not None and is_primary != image.is_primary:
            if is_primary:
                await self.images.clear_primary(property_id, except_id=image_id)
            values["is_primary"] = is_primary
            relocated = await self.uploads.move(
                image.storage_key, folder=storage_folder(property_id, primary=is_primary)
            )
            if relocated:
                values["storage_key"] = relocated

        if values:
            image = await self.images.update(image, **values)
            self._invalidate(listing)
        return image

    async def delete_image(
        self, property_id: uuid.UUID, image_id: uuid.UUID, *, actor: User
    ) -> None:
        """Remove a photograph and the file behind it.

        The row goes first and the file second. An orphaned file is a
        housekeeping problem; an orphaned row is a listing rendering a broken
        image, which is the worse of the two.

        When the lead photograph is removed the next one in the gallery is
        promoted in its place — relocated as well as re-flagged — so a listing
        that still holds pictures does not fall back to showing none.

        Args:
            property_id: Listing the photograph belongs to.
            image_id: Photograph to remove.
            actor: Account making the request.

        Raises:
            PropertyNotFoundError: If no listing carries that identifier.
            PropertyImageNotFoundError: If the photograph is not filed under it.
            ForbiddenError: If the actor does not manage the listing.
        """
        listing = await self._require_property(property_id)
        self._require_manager(listing, actor)
        image = await self._require_image(image_id, property_id)

        was_primary = image.is_primary
        key = image.storage_key
        await self.images.delete(image)

        if was_primary:
            await self._promote_next(property_id)

        self._invalidate(listing)
        await self.uploads.delete(key)
        self.log.info("Removed image {} from property {}", image_id, property_id)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @property
    def _size_limit(self) -> int:
        """Return the largest photograph accepted for a listing.

        A deployment that raises the platform-wide upload limit above the
        property ceiling means it, so the wider of the two wins.
        """
        return max(MAX_PROPERTY_IMAGE_SIZE_BYTES, self.settings.MAX_UPLOAD_SIZE_BYTES)

    def _invalidate(self, listing: Property) -> None:
        """Drop the listing's cached image collection.

        The photographs are written through their own repository, so the
        ``Property`` already loaded in this session still holds the collection
        as it was before. Left alone, a read taken after a write in the same
        session — deleting an image and re-rendering the listing — would answer
        from the stale collection and show a photograph that no longer exists.
        Expiring it makes the next access re-read.
        """
        self.session.expire(listing, ["images"])

    async def _require_property(self, property_id: uuid.UUID) -> Property:
        """Return the listing, or raise when it does not exist."""
        listing = await self.properties.get(property_id)
        if listing is None:
            raise PropertyNotFoundError()
        return listing

    async def _require_image(self, image_id: uuid.UUID, property_id: uuid.UUID) -> PropertyImage:
        """Return the photograph, or raise when it is not on that listing."""
        image = await self.images.get_for_property(image_id, property_id)
        if image is None:
            raise PropertyImageNotFoundError()
        return image

    @staticmethod
    def _require_manager(listing: Property, actor: User) -> None:
        """Reject an account that does not manage the listing.

        Args:
            listing: The listing being changed.
            actor: Account making the request.

        Raises:
            ForbiddenError: If the actor neither owns the listing nor holds
                platform privileges.
        """
        if actor.is_superuser:
            return
        if listing.owner_user_id is not None and listing.owner_user_id == actor.id:
            return
        raise ForbiddenError("You do not manage this property.")

    async def _promote_next(self, property_id: uuid.UUID) -> None:
        """Make the first remaining gallery photograph the lead one."""
        remaining = await self.images.list_for_property(property_id)
        if not remaining:
            return

        successor = remaining[0]
        relocated = await self.uploads.move(
            successor.storage_key, folder=storage_folder(property_id, primary=True)
        )
        await self.images.update(
            successor,
            is_primary=True,
            storage_key=relocated or successor.storage_key,
        )
        self.log.info("Promoted image {} to lead property {}", successor.id, property_id)


__all__ = ["PropertyImageService", "storage_folder"]
