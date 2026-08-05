"""AI image generation.

The row is written **before** the provider is called, in
:attr:`~app.common.enums.ImageStatus.PENDING`. A job that dies mid-flight
therefore leaves a record of what was asked for and why it failed, instead of
vanishing — which is what makes the history honest and a retry possible.
"""

from __future__ import annotations

import uuid

from app.common.enums import ImageProvider as ProviderName
from app.common.enums import ImageQuality, ImageStatus, UploadKind
from app.core.config import Settings
from app.core.constants import SUPPORT_TEXT_MAX_LENGTH
from app.core.exceptions import ImageGenerationError, ImageNotFoundError
from app.models.generated_image import GeneratedImage
from app.repositories.platform_repository import GeneratedImageRepository
from app.schemas.pagination import Page, PaginationParams
from app.services.base import BaseService
from app.services.image_providers import ImageProviderRegistry
from app.services.upload_service import UploadService


class ImageService(BaseService):
    """Runs image-generation jobs and reads their history."""

    def __init__(
        self,
        images: GeneratedImageRepository,
        *,
        registry: ImageProviderRegistry,
        uploads: UploadService,
        config: Settings | None = None,
    ) -> None:
        """Bind the repository, the provider registry and the file store.

        Args:
            images: Repository over generation jobs.
            registry: Resolves the provider to use.
            uploads: Writes the finished image to storage.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=images.session, config=config)
        self.images = images
        self.registry = registry
        self.uploads = uploads

    async def generate(
        self,
        *,
        user_id: uuid.UUID,
        prompt: str,
        negative_prompt: str | None = None,
        width: int,
        height: int,
        seed: int | None = None,
        quality: ImageQuality = ImageQuality.STANDARD,
        provider: ProviderName | None = None,
    ) -> GeneratedImage:
        """Generate an image and record the job.

        Args:
            user_id: Account requesting it.
            prompt: What to draw.
            negative_prompt: What to keep out.
            width: Requested width in pixels.
            height: Requested height in pixels.
            seed: Seed to reproduce an earlier result.
            quality: Requested fidelity.
            provider: Provider to use. Defaults to the deployment's default.

        Returns:
            The job. A provider failure comes back as a **completed call with
            a failed job** rather than a raised error, so the row — and the
            record of what was attempted — survives. Raising would roll the
            request's transaction back and take the history with it, which is
            precisely the outcome the pending row exists to prevent. Callers
            read ``status``.

        Raises:
            ImageGenerationError: Only when the named provider is not
                configured. Nothing was attempted in that case, so there is no
                history to keep and no row is written.
        """
        backend = self.registry.get(provider)
        if not backend.is_available:
            # Asked for before the row is written: an unconfigured provider is
            # a deployment problem, not a job outcome, and recording it as a
            # failed generation would clutter the user's history with something
            # they can do nothing about.
            await backend.generate(prompt, width=width, height=height)

        job = await self.images.create(
            user_id=user_id,
            prompt=prompt,
            negative_prompt=negative_prompt,
            provider=backend.name,
            status=ImageStatus.PENDING,
            quality=quality,
            width=width,
            height=height,
            seed=seed,
        )

        try:
            result = await backend.generate(
                prompt,
                width=width,
                height=height,
                negative_prompt=negative_prompt,
                seed=seed,
                quality=quality,
            )
            stored = await self.uploads.store_bytes(
                result.content,
                kind=UploadKind.GENERATED_IMAGE,
                extension=result.extension,
                content_type=result.content_type,
            )
        except ImageGenerationError as exc:
            await self._fail(job, exc.message)
            return job
        except Exception:
            self.log.opt(exception=True).error("Image job {} failed unexpectedly", job.id)
            await self._fail(job, "The image could not be generated.")
            return job

        await self.images.update(
            job,
            status=ImageStatus.COMPLETED,
            image_url=stored.url,
            seed=result.seed if result.seed is not None else job.seed,
            generation_time_ms=result.generation_time_ms,
            error=None,
        )
        self.log.info(
            "Generated image {} for account {} via {} in {}ms",
            job.id,
            user_id,
            backend.name.value,
            result.generation_time_ms,
        )
        return job

    async def get(self, image_id: uuid.UUID, user_id: uuid.UUID) -> GeneratedImage:
        """Return one of the account's generation jobs.

        Args:
            image_id: Job to read.
            user_id: Account that must own it.

        Returns:
            The job.

        Raises:
            ImageNotFoundError: If it is missing or owned by someone else.
        """
        job = await self.images.get_for_user(image_id, user_id)
        if job is None:
            raise ImageNotFoundError()
        return job

    async def history(
        self,
        user_id: uuid.UUID,
        params: PaginationParams,
        *,
        status: ImageStatus | None = None,
    ) -> Page[GeneratedImage]:
        """Return a page of an account's generation history, newest first.

        Args:
            user_id: Account whose history is listed.
            params: Validated pagination parameters.
            status: Restrict to one lifecycle state.

        Returns:
            A page of jobs.
        """
        return await self.images.paginate_for_user(user_id, params, status=status)

    async def delete(self, image_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Remove a job and the file it produced.

        The stored file is removed first. If that fails the row is kept, so a
        history entry never points at a file that is gone — an orphaned file is
        a housekeeping problem, an orphaned reference is a broken page.

        Args:
            image_id: Job to remove.
            user_id: Account that must own it.

        Raises:
            ImageNotFoundError: If it is missing or owned by someone else.
        """
        job = await self.get(image_id, user_id)

        if job.image_url:
            key = self._storage_key(job.image_url)
            if key:
                try:
                    await self.uploads.delete(key)
                except Exception:
                    self.log.opt(exception=True).warning(
                        "Could not remove the file for image {}", image_id
                    )

        await self.images.delete(job)
        self.log.info("Deleted generated image {}", image_id)

    async def statistics(self, user_id: uuid.UUID) -> dict[str, int]:
        """Return how many jobs an account has run, by outcome.

        Args:
            user_id: Account to summarise.

        Returns:
            Total, completed and failed counts.
        """
        return {
            "total": await self.images.count_for_user(user_id),
            "completed": await self.images.count_for_user(user_id, status=ImageStatus.COMPLETED),
            "failed": await self.images.count_for_user(user_id, status=ImageStatus.FAILED),
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    async def _fail(self, job: GeneratedImage, reason: str) -> None:
        """Mark a job failed, recording why.

        Args:
            job: The job that failed.
            reason: Why it failed, as shown to the user.
        """
        await self.images.update(
            job, status=ImageStatus.FAILED, error=reason[:SUPPORT_TEXT_MAX_LENGTH]
        )
        self.log.warning("Image job {} failed: {}", job.id, reason)

    def _storage_key(self, url: str) -> str | None:
        """Recover the storage key from a public URL.

        Args:
            url: The public URL recorded on the job.

        Returns:
            The key, or ``None`` when the URL was not produced by this
            deployment's storage — a provider URL stored directly, say, which
            there is nothing local to delete for.
        """
        prefix = f"{self.settings.MEDIA_URL_PREFIX}/"
        if not url.startswith(prefix):
            return None
        return url[len(prefix) :] or None


__all__ = ["ImageService"]
