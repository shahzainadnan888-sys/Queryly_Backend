"""File uploads and AI image generation."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Path, Query, UploadFile, status

from app.common.enums import (
    ActivityType,
    ImageStatus,
    NotificationType,
    UploadKind,
)
from app.core.constants import (
    ALLOWED_ATTACHMENT_IMAGE_TYPES,
    ALLOWED_DOCUMENT_TYPES,
    ALLOWED_IMAGE_TYPES,
    Tags,
)
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    ImageRegistryDep,
    ImageServiceDep,
    NotificationServiceDep,
    PaginationDep,
    SettingsServiceDep,
    UploadServiceDep,
    UserServiceDep,
)
from app.schemas.platform import (
    ClearedResponse,
    GeneratedImageResponse,
    GenerateImageRequest,
    ImageStatisticsResponse,
    UploadResponse,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.utils.response import paginated_response, success_response

router = APIRouter()

_AUTH: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED)
_UPLOAD_ERRORS: ResponseSpec = error_responses(
    status.HTTP_401_UNAUTHORIZED,
    status.HTTP_413_CONTENT_TOO_LARGE,
    status.HTTP_422_UNPROCESSABLE_CONTENT,
)
_IMAGE_ERRORS: ResponseSpec = error_responses(
    status.HTTP_401_UNAUTHORIZED,
    status.HTTP_422_UNPROCESSABLE_CONTENT,
    status.HTTP_502_BAD_GATEWAY,
)
_NOT_FOUND: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED, status.HTTP_404_NOT_FOUND)

ImageIdPath = Annotated[uuid.UUID, Path(description="Generated-image identifier.")]

upload_router = APIRouter(prefix="/upload", tags=[Tags.UPLOADS.value])
image_router = APIRouter(prefix="/images", tags=[Tags.IMAGES.value])

_AVATAR_TYPES = ", ".join(f"`{t}`" for t in sorted(ALLOWED_IMAGE_TYPES))
_ATTACHMENT_TYPES = ", ".join(
    f"`{t}`" for t in sorted(ALLOWED_ATTACHMENT_IMAGE_TYPES | ALLOWED_DOCUMENT_TYPES)
)


# ----------------------------------------------------------------------
# Uploads
# ----------------------------------------------------------------------
@upload_router.post(
    "/avatar",
    response_model=APIResponse[UploadResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Upload an avatar",
    description=(
        f"Stores a profile picture and sets it on the signed-in account.\n\n"
        f"**Accepted:** {_AVATAR_TYPES}. Narrower than an attachment on "
        "purpose — an avatar is re-displayed in a fixed frame, so an animated "
        "GIF has nothing to offer there.\n\n"
        "**The format is read from the file's bytes**, never from the "
        "`Content-Type` you send or the filename's extension; both are "
        "trivially forged. A file whose leading bytes are not a supported "
        "image is rejected with a 422 whatever it claims to be.\n\n"
        "The stored path is generated server-side from a UUID, so your "
        "filename never touches the filesystem — it is echoed back as "
        "`filename` for display and otherwise ignored."
    ),
    responses=_UPLOAD_ERRORS,
)
async def upload_avatar(
    user: ActiveUserDep,
    uploads: UploadServiceDep,
    users: UserServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
    file: Annotated[UploadFile, File(description="The image to store.")],
) -> APIResponse[UploadResponse]:
    """Store an avatar for the caller and set it on their account."""
    result = await uploads.upload(file, kind=UploadKind.AVATAR)
    await users.users.set_profile_picture(user, result.key)

    background.add_task(
        notifications.notify,
        user_id=user.id,
        type=NotificationType.AVATAR_UPDATED,
        title="Profile picture updated",
        message="Your new profile picture is live.",
        action_url="/settings/profile",
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.AVATAR_CHANGED,
        title="Changed profile picture",
        metadata={"key": result.key},
    )
    return success_response(
        UploadResponse.model_validate(result, from_attributes=True),
        message="Profile picture updated.",
    )


@upload_router.post(
    "/attachment",
    response_model=APIResponse[UploadResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Upload an attachment",
    description=(
        f"Stores a file and returns its metadata, ready to attach to a chat "
        f"message.\n\n"
        f"**Accepted:** {_ATTACHMENT_TYPES}.\n\n"
        "As with an avatar, the format is determined from the **bytes**. A "
        "plain-text file has no magic number — any byte sequence is valid text "
        "— so it is accepted on the strength of decoding as UTF-8 and "
        "containing no NUL byte instead.\n\n"
        "Persist the returned `key`, not the `url`: a change of storage "
        "backend invalidates a URL but not a key."
    ),
    responses=_UPLOAD_ERRORS,
)
async def upload_attachment(
    user: ActiveUserDep,
    uploads: UploadServiceDep,
    file: Annotated[UploadFile, File(description="The file to store.")],
) -> APIResponse[UploadResponse]:
    """Store an attachment for the caller."""
    result = await uploads.upload(file, kind=UploadKind.ATTACHMENT)
    return success_response(
        UploadResponse.model_validate(result, from_attributes=True), message="File uploaded."
    )


@upload_router.delete(
    "/{key:path}",
    response_model=APIResponse[ClearedResponse],
    summary="Delete an uploaded file",
    description=(
        "Removes a stored file by its storage key, e.g. "
        "`attachments/6f1c9a2e.png`.\n\n"
        "Removing a file that is already gone is **not** an error — the "
        "caller's intent, that the file no longer exist, already holds."
    ),
    responses=_AUTH,
)
async def delete_upload(
    key: Annotated[str, Path(description="Storage key of the file.")],
    _: ActiveUserDep,
    uploads: UploadServiceDep,
) -> APIResponse[ClearedResponse]:
    """Remove a stored file."""
    removed = await uploads.delete(key)
    return success_response(
        ClearedResponse(deleted=int(removed)),
        message="File deleted." if removed else "No such file; nothing to delete.",
    )


# ----------------------------------------------------------------------
# Image generation
# ----------------------------------------------------------------------
@image_router.post(
    "/generate",
    response_model=APIResponse[GeneratedImageResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Generate an image",
    description=(
        "Generates an image from a prompt and returns the job.\n\n"
        "**Check `status`.** A provider failure comes back as `201` with "
        '`status: "failed"` and the reason in `error` — not as an HTTP '
        "error. The job row is written before the provider is called, and "
        "raising would roll the transaction back and take that record with "
        "it, so a failed attempt would vanish from your history instead of "
        "explaining itself. `image_url` is populated only when `status` is "
        "`completed`.\n\n"
        "`quality` defaults to your saved preference. `seed` reproduces an "
        "earlier result — read it off a previous job and send it back.\n\n"
        "Providers sit behind an abstraction; `provider` selects one. Naming "
        "an unconfigured provider **is** a 502, and writes no history: nothing "
        "was attempted, and the message says exactly what that provider would "
        "need. Call `GET /images/statistics` for the ones available."
    ),
    responses=_IMAGE_ERRORS,
)
async def generate_image(
    payload: GenerateImageRequest,
    user: ActiveUserDep,
    images: ImageServiceDep,
    settings: SettingsServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[GeneratedImageResponse]:
    """Generate an image for the caller."""
    quality = payload.quality
    if quality is None:
        preferences = await settings.get(user)
        quality = preferences["image_quality"]

    job = await images.generate(
        user_id=user.id,
        prompt=payload.prompt,
        negative_prompt=payload.negative_prompt,
        width=payload.width,
        height=payload.height,
        seed=payload.seed,
        quality=quality,
        provider=payload.provider,
    )

    succeeded = job.status is ImageStatus.COMPLETED
    if succeeded:
        # Only announce a success. Telling someone "your image is ready" when
        # it is not would be worse than saying nothing, and the failure is
        # already in the response they are reading.
        background.add_task(
            notifications.notify,
            user_id=user.id,
            type=NotificationType.IMAGE_GENERATED,
            title="Your image is ready",
            message=payload.prompt[:120],
            action_url=f"/images/{job.id}",
            metadata={"image_id": str(job.id)},
        )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.IMAGE_GENERATED,
        title="Generated an image" if succeeded else "Image generation failed",
        description=payload.prompt[:200],
        metadata={
            "image_id": str(job.id),
            "provider": job.provider.value,
            "status": job.status.value,
        },
    )
    return success_response(
        GeneratedImageResponse.model_validate(job),
        message="Image generated." if succeeded else "Image generation failed.",
    )


@image_router.get(
    "/history",
    response_model=APIResponse[list[GeneratedImageResponse]],
    summary="My generated images",
    description=(
        "Returns the signed-in user's generation history, newest first, with "
        "pagination metadata in `meta.pagination`.\n\n"
        "Failed jobs are included and carry the reason in `error`; filter with "
        "`status` to hide them."
    ),
    responses=_AUTH,
)
async def image_history(
    user: ActiveUserDep,
    images: ImageServiceDep,
    pagination: PaginationDep,
    status_filter: Annotated[
        ImageStatus | None, Query(alias="status", description="Lifecycle state.")
    ] = None,
) -> APIResponse[list[GeneratedImageResponse]]:
    """Return a page of the caller's generation history."""
    page = await images.history(user.id, pagination, status=status_filter)
    return paginated_response(
        [GeneratedImageResponse.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Image history retrieved.",
    )


@image_router.get(
    "/statistics",
    response_model=APIResponse[ImageStatisticsResponse],
    summary="My image statistics",
    description=(
        "Returns how many generation jobs the signed-in user has run, split by "
        "outcome, plus the providers this deployment can currently use."
    ),
    responses=_AUTH,
)
async def image_statistics(
    user: ActiveUserDep, images: ImageServiceDep, registry: ImageRegistryDep
) -> APIResponse[ImageStatisticsResponse]:
    """Return the caller's generation statistics."""
    stats = await images.statistics(user.id)
    return success_response(
        ImageStatisticsResponse(**stats, providers_available=registry.available()),
        message="Image statistics retrieved.",
    )


@image_router.get(
    "/{image_id}",
    response_model=APIResponse[GeneratedImageResponse],
    summary="Get a generated image",
    description=(
        "Returns one of the signed-in user's generation jobs, with the prompt "
        "it ran, the parameters used and the seed — everything needed to "
        "reproduce it."
    ),
    responses=_NOT_FOUND,
)
async def get_image(
    image_id: ImageIdPath, user: ActiveUserDep, images: ImageServiceDep
) -> APIResponse[GeneratedImageResponse]:
    """Return one of the caller's generation jobs."""
    job = await images.get(image_id, user.id)
    return success_response(GeneratedImageResponse.model_validate(job), message="Image retrieved.")


@image_router.delete(
    "/{image_id}",
    response_model=APIResponse[ClearedResponse],
    summary="Delete a generated image",
    description=(
        "Removes a generation job and the file it produced.\n\n"
        "The file is removed first: if that fails the row is kept, so a "
        "history entry never points at a file that is gone. An orphaned file "
        "is a housekeeping problem; an orphaned reference is a broken page."
    ),
    responses=_NOT_FOUND,
)
async def delete_image(
    image_id: ImageIdPath, user: ActiveUserDep, images: ImageServiceDep
) -> APIResponse[ClearedResponse]:
    """Remove one of the caller's generation jobs."""
    await images.delete(image_id, user.id)
    return success_response(ClearedResponse(deleted=1), message="Image deleted.")


router.include_router(upload_router)
router.include_router(image_router)

__all__ = ["router"]
