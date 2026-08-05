"""Request and response schemas for preferences, onboarding and app config."""

from __future__ import annotations

from typing import Self

from pydantic import Field, model_validator

from app.common.enums import ImageQuality, Theme
from app.core.constants import (
    MAX_SEARCH_RADIUS_METERS,
    MIN_SEARCH_RADIUS_METERS,
    MODEL_NAME_MAX_LENGTH,
)
from app.schemas.common import BaseSchema
from app.schemas.fields import AccentColor, LanguageTag, TimezoneName


class SettingsResponse(BaseSchema):
    """Every preference an account holds.

    Presented as one object even though it is stored across two tables: which
    table a field lives in is a persistence detail, not something a client
    should have to know.
    """

    theme: Theme = Field(description="Colour scheme.")
    accent_color: str = Field(description="Interface accent colour.")
    language: str = Field(description="Preferred BCP 47 language tag.")
    timezone: str = Field(description="IANA timezone name.")
    sidebar_collapsed: bool = Field(description="Whether the sidebar starts collapsed.")
    animations_enabled: bool = Field(description="Whether transitions are animated.")
    notifications_enabled: bool = Field(description="Whether notifications are delivered.")
    sound_enabled: bool = Field(description="Whether notifications play a sound.")
    image_quality: ImageQuality = Field(description="Fidelity requested for generated images.")
    search_radius_meters: int = Field(description="Default radius for a nearby search.")
    ai_model: str | None = Field(
        default=None, description="Preferred chat model; `null` follows the deployment default."
    )


class UpdateSettingsRequest(BaseSchema):
    """Partial preference update; omitted fields are left untouched."""

    model_config = BaseSchema.model_config | {
        "json_schema_extra": {
            "example": {
                "theme": "dark",
                "accent_color": "violet",
                "sidebar_collapsed": True,
                "search_radius_meters": 8000,
            }
        }
    }

    theme: Theme | None = Field(default=None, description="Colour scheme.")
    accent_color: AccentColor | None = Field(default=None, description="Accent colour.")
    language: LanguageTag | None = Field(default=None, description="Preferred language tag.")
    timezone: TimezoneName | None = Field(default=None, description="IANA timezone name.")
    sidebar_collapsed: bool | None = Field(
        default=None, description="Whether the sidebar starts collapsed."
    )
    animations_enabled: bool | None = Field(
        default=None, description="Whether transitions are animated."
    )
    notifications_enabled: bool | None = Field(
        default=None, description="Whether notifications are delivered."
    )
    sound_enabled: bool | None = Field(
        default=None, description="Whether notifications play a sound."
    )
    image_quality: ImageQuality | None = Field(
        default=None, description="Fidelity requested for generated images."
    )
    search_radius_meters: int | None = Field(
        default=None,
        ge=MIN_SEARCH_RADIUS_METERS,
        le=MAX_SEARCH_RADIUS_METERS,
        description="Default radius for a nearby search, in metres.",
    )
    ai_model: str | None = Field(
        default=None,
        max_length=MODEL_NAME_MAX_LENGTH,
        description="Preferred chat model.",
    )

    @model_validator(mode="after")
    def _reject_empty_update(self) -> Self:
        """Reject a request that would change nothing."""
        if not self.model_fields_set:
            raise ValueError("at least one preference must be supplied")
        return self


class OnboardingStep(BaseSchema):
    """One step in the first-run flow."""

    key: str = Field(description="Stable identifier of the step.")
    title: str = Field(description="Heading shown to the user.")
    description: str = Field(description="What the step asks for.")


class OnboardingStatus(BaseSchema):
    """Whether the first-run flow still needs to be shown."""

    completed: bool = Field(
        description="Once `true`, the flow is never shown again for this account."
    )
    steps: list[OnboardingStep] = Field(description="The steps a client walks through.")


class FeatureFlags(BaseSchema):
    """Which capabilities this deployment has wired up."""

    ai_chat: bool = Field(description="Whether an AI provider key is configured.")
    web_search: bool = Field(description="Whether a search provider key is configured.")
    maps: bool = Field(description="Whether maps and nearby search are available.")
    image_generation: bool = Field(description="Whether image generation is available.")
    streaming: bool = Field(description="Whether token streaming is enabled.")


class AppConfigResponse(BaseSchema):
    """The deployment configuration a client may safely read.

    Hand-picked rather than derived from the settings object: an allow-list
    cannot leak a credential when a new setting is added, whereas a deny-list
    eventually will.
    """

    app_name: str = Field(description="Product name.")
    version: str = Field(description="Running version.")
    environment: str = Field(description="Deployment environment.")
    api_prefix: str = Field(description="Prefix every versioned route sits behind.")
    max_upload_size_mb: float = Field(description="Largest upload accepted, in megabytes.")
    supported_languages: list[str] = Field(description="Languages the interface ships with.")
    supported_themes: list[str] = Field(description="Colour schemes available.")
    supported_accent_colors: list[str] = Field(description="Accent palettes available.")
    image_quality_options: list[str] = Field(description="Image fidelity options.")
    default_search_radius_meters: int = Field(description="Radius used when none is set.")
    min_search_radius_meters: int = Field(description="Smallest radius accepted.")
    max_search_radius_meters: int = Field(description="Largest radius accepted.")
    features: FeatureFlags = Field(description="Which capabilities are wired up.")


__all__ = [
    "AppConfigResponse",
    "FeatureFlags",
    "OnboardingStatus",
    "OnboardingStep",
    "SettingsResponse",
    "UpdateSettingsRequest",
]
