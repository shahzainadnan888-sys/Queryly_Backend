"""User preferences, first-run onboarding and the public app configuration."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, status

from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    NotificationServiceDep,
    SettingsServiceDep,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.schemas.settings import (
    AppConfigResponse,
    OnboardingStatus,
    SettingsResponse,
    UpdateSettingsRequest,
)
from app.utils.response import success_response

router = APIRouter(tags=[Tags.SETTINGS.value])

_AUTH: ResponseSpec = error_responses(status.HTTP_401_UNAUTHORIZED)
_AUTH_OR_INVALID: ResponseSpec = error_responses(
    status.HTTP_401_UNAUTHORIZED, status.HTTP_422_UNPROCESSABLE_CONTENT
)


@router.get(
    "/settings",
    response_model=APIResponse[SettingsResponse],
    summary="Get my settings",
    description=(
        "Returns every preference the signed-in user holds: theme, accent "
        "colour, language, timezone, interface toggles and the defaults "
        "applied to search and image generation.\n\n"
        "A user who has never opened the settings screen gets a complete "
        "object of defaults rather than an empty one, so a client never has to "
        "handle a missing field."
    ),
    responses=_AUTH,
)
async def get_settings(
    user: ActiveUserDep, settings: SettingsServiceDep
) -> APIResponse[SettingsResponse]:
    """Return the caller's preferences."""
    values = await settings.get(user)
    return success_response(SettingsResponse.model_validate(values), message="Settings retrieved.")


@router.patch(
    "/settings",
    response_model=APIResponse[SettingsResponse],
    summary="Update my settings",
    description=(
        "Applies a partial update. **Only the keys actually present are "
        "written**, so sending one toggle does not reset the rest to their "
        "defaults.\n\n"
        "`accent_color` must be one of the palettes the deployment ships — "
        "read them from `GET /app/config`. `search_radius_meters` is bounded "
        "by the same endpoint's minimum and maximum.\n\n"
        "Returns the complete settings object, not just what changed."
    ),
    responses=_AUTH_OR_INVALID,
)
async def update_settings(
    payload: UpdateSettingsRequest,
    user: ActiveUserDep,
    settings: SettingsServiceDep,
    notifications: NotificationServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[SettingsResponse]:
    """Apply a partial preference update for the caller."""
    values, changed = await settings.update(
        user, payload.model_dump(exclude_unset=True, exclude_none=True)
    )
    for notification_type, activity_type in settings.announcements(changed):
        background.add_task(
            notifications.notify,
            user_id=user.id,
            type=notification_type,
            title="Appearance updated",
            message="Your new look has been saved.",
            action_url="/settings/appearance",
        )
        background.add_task(
            activity.record,
            user_id=user.id,
            activity_type=activity_type,
            title="Updated appearance settings",
            metadata={"changed": changed},
        )
    return success_response(
        SettingsResponse.model_validate(values),
        message=f"Updated {len(changed)} setting(s)." if changed else "No changes to apply.",
    )


@router.get(
    "/onboarding",
    response_model=APIResponse[OnboardingStatus],
    summary="Get onboarding status",
    description=(
        "Returns whether the signed-in user still needs the first-run flow, "
        "along with the steps to walk them through.\n\n"
        "Once `completed` is `true` it stays true — the flow is never shown "
        "again for that account."
    ),
    responses=_AUTH,
)
async def get_onboarding(
    user: ActiveUserDep, settings: SettingsServiceDep
) -> APIResponse[OnboardingStatus]:
    """Return the caller's onboarding status."""
    status_payload = await settings.onboarding_status(user)
    return success_response(
        OnboardingStatus.model_validate(status_payload),
        message="Onboarding status retrieved.",
    )


@router.post(
    "/onboarding/complete",
    response_model=APIResponse[OnboardingStatus],
    summary="Complete onboarding",
    description=(
        "Marks the first-run flow as finished. After this the user is never "
        "asked again.\n\n"
        "**Idempotent** — completing an already-completed flow succeeds, so a "
        "client retrying a flaky request does not have to special-case it."
    ),
    responses=_AUTH,
)
async def complete_onboarding(
    user: ActiveUserDep, settings: SettingsServiceDep
) -> APIResponse[OnboardingStatus]:
    """Mark the caller's onboarding as finished."""
    status_payload = await settings.complete_onboarding(user)
    return success_response(
        OnboardingStatus.model_validate(status_payload), message="Onboarding completed."
    )


@router.get(
    "/app/config",
    response_model=APIResponse[AppConfigResponse],
    summary="Application configuration",
    description=(
        "Returns the deployment configuration a client needs at boot: the "
        "product name and version, the upload limit, the languages, themes and "
        "accent palettes available, the search-radius bounds, and which "
        "features are wired up.\n\n"
        "Build pickers and validators from this rather than hard-coding lists "
        "that drift from the server.\n\n"
        "The payload is an **allow-list**, hand-picked field by field, so a "
        "credential added to the settings object can never appear here.\n\n"
        "This endpoint is **public**: a client needs it before anyone signs in."
    ),
)
async def get_app_config(settings: SettingsServiceDep) -> APIResponse[AppConfigResponse]:
    """Return the public application configuration."""
    return success_response(
        AppConfigResponse.model_validate(settings.app_config()),
        message="Application configuration retrieved.",
    )


__all__ = ["router"]
