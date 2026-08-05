"""Schemas for notifications, activity, uploads and image generation."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.common.enums import (
    ActivityType,
    ImageProvider,
    ImageQuality,
    ImageStatus,
    NotificationCategory,
    NotificationPriority,
    NotificationType,
)
from app.core.constants import (
    DEFAULT_IMAGE_DIMENSION,
    IMAGE_PROMPT_MAX_LENGTH,
    MAX_IMAGE_DIMENSION,
    MIN_IMAGE_DIMENSION,
)
from app.schemas.common import BaseSchema, EntitySchema


# ----------------------------------------------------------------------
# Notifications
# ----------------------------------------------------------------------
class NotificationResponse(EntitySchema):
    """One entry in a user's feed."""

    type: NotificationType = Field(description="The event being reported.")
    category: NotificationCategory = Field(description="Grouping used to filter the feed.")
    priority: NotificationPriority = Field(description="How prominently to surface it.")
    title: str = Field(description="Short headline.")
    message: str = Field(description="Body text.")
    icon: str | None = Field(default=None, description="Icon identifier to render.")
    read: bool = Field(description="Whether the user has seen it.")
    read_at: datetime | None = Field(default=None, description="When it was read, in UTC.")
    action_url: str | None = Field(
        default=None, description="Where to navigate when the entry is clicked."
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias="payload",
        serialization_alias="metadata",
        description="Structured context about the event.",
    )


class UnreadCountResponse(BaseSchema):
    """How many entries a user has not seen."""

    unread: int = Field(ge=0, description="Total unread entries.")
    by_category: dict[str, int] = Field(
        default_factory=dict, description="Unread entries in each grouping."
    )


class MarkedReadResponse(BaseSchema):
    """How many entries a bulk read-marking changed."""

    updated: int = Field(ge=0, description="Entries marked as read.")


# ----------------------------------------------------------------------
# Activity
# ----------------------------------------------------------------------
class ActivityResponse(EntitySchema):
    """One entry in a user's audit timeline."""

    activity_type: ActivityType = Field(description="What kind of action was taken.")
    title: str = Field(description="Short human-readable summary.")
    description: str | None = Field(default=None, description="Longer explanation.")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias="payload",
        serialization_alias="metadata",
        description="Structured context about the action.",
    )
    ip_address: str | None = Field(default=None, description="Address the request came from.")
    user_agent: str | None = Field(default=None, description="Client that made it.")


class ClearedResponse(BaseSchema):
    """How many rows a bulk delete removed."""

    deleted: int = Field(ge=0, description="Rows removed.")


# ----------------------------------------------------------------------
# Uploads
# ----------------------------------------------------------------------
class UploadResponse(BaseSchema):
    """A file that was accepted and stored."""

    key: str = Field(
        description=(
            "Storage key. Persist this rather than the URL — a change of "
            "storage backend invalidates a URL but not a key."
        )
    )
    url: str = Field(description="Public URL of the stored file.")
    filename: str = Field(
        description="The name you sent, sanitised. Never used as the stored path."
    )
    content_type: str = Field(
        description="Format identified from the file's **bytes**, not from what was declared."
    )
    size_bytes: int = Field(ge=0, description="Size of the stored file.")


# ----------------------------------------------------------------------
# Image generation
# ----------------------------------------------------------------------
class GenerateImageRequest(BaseSchema):
    """Payload accepted when asking for an image."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "prompt": "A sunlit apartment balcony overlooking Islamabad, golden hour",
                "negative_prompt": "text, watermark, people",
                "width": 1024,
                "height": 1024,
            }
        }
    }

    prompt: str = Field(
        min_length=3,
        max_length=IMAGE_PROMPT_MAX_LENGTH,
        description="What to draw.",
    )
    negative_prompt: str | None = Field(
        default=None,
        max_length=IMAGE_PROMPT_MAX_LENGTH,
        description="What to keep out of the image.",
    )
    width: int = Field(
        default=DEFAULT_IMAGE_DIMENSION,
        ge=MIN_IMAGE_DIMENSION,
        le=MAX_IMAGE_DIMENSION,
        description="Width in pixels.",
    )
    height: int = Field(
        default=DEFAULT_IMAGE_DIMENSION,
        ge=MIN_IMAGE_DIMENSION,
        le=MAX_IMAGE_DIMENSION,
        description="Height in pixels.",
    )
    seed: int | None = Field(
        default=None,
        ge=0,
        description="Seed to reproduce an earlier result. Omit for a fresh one.",
    )
    quality: ImageQuality | None = Field(
        default=None,
        description="Fidelity to request. Defaults to your saved preference.",
    )
    provider: ImageProvider | None = Field(
        default=None,
        description=(
            "Provider to use. Defaults to the deployment's. Naming one that is "
            "not configured returns a 502 saying what it would need."
        ),
    )


class GeneratedImageResponse(EntitySchema):
    """One image-generation job."""

    prompt: str = Field(description="What was asked for.")
    negative_prompt: str | None = Field(default=None, description="What was excluded.")
    provider: ImageProvider = Field(description="Backend that served it.")
    status: ImageStatus = Field(description="Where the job is in its lifecycle.")
    quality: ImageQuality = Field(description="Fidelity requested.")
    width: int = Field(ge=0, description="Width in pixels.")
    height: int = Field(ge=0, description="Height in pixels.")
    seed: int | None = Field(default=None, description="Seed used, when reported.")
    image_url: str | None = Field(
        default=None, description="Public URL; `null` until the job completes."
    )
    error: str | None = Field(default=None, description="Why it failed, when it did.")
    generation_time_ms: int | None = Field(
        default=None, ge=0, description="How long the provider took."
    )


class ImageStatisticsResponse(BaseSchema):
    """How many generation jobs an account has run."""

    total: int = Field(ge=0, description="Jobs run.")
    completed: int = Field(ge=0, description="Jobs that produced an image.")
    failed: int = Field(ge=0, description="Jobs that failed.")
    providers_available: list[str] = Field(
        default_factory=list, description="Providers this deployment can currently use."
    )


__all__ = [
    "ActivityResponse",
    "ClearedResponse",
    "GenerateImageRequest",
    "GeneratedImageResponse",
    "ImageStatisticsResponse",
    "MarkedReadResponse",
    "NotificationResponse",
    "UnreadCountResponse",
    "UploadResponse",
]
