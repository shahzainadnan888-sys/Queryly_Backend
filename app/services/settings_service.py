"""Per-account preferences and the first-run onboarding flag.

Preferences live in two places, and the split is deliberate. Theme, accent,
language and timezone sit on the account row because they are needed wherever
the account is — every authenticated request already loads it, so reading them
costs nothing. Everything else lives in ``user_settings``, so a widening list
of toggles never inflates the hottest query in the application.

This service is the seam that hides that split: callers see one settings
object, and moving a field from one table to the other changes only this
module.
"""

from __future__ import annotations

from typing import Any

from app.common.enums import ActivityType, ImageQuality, NotificationType, Theme
from app.core.config import Settings
from app.core.constants import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_SEARCH_RADIUS_METERS,
    MAX_SEARCH_RADIUS_METERS,
    MIN_SEARCH_RADIUS_METERS,
    SUPPORTED_ACCENT_COLORS,
    SUPPORTED_LANGUAGES,
)
from app.models.user import User
from app.models.user_settings import UserSettings
from app.repositories.platform_repository import UserSettingsRepository
from app.repositories.user_repository import UserRepository
from app.services.base import BaseService

#: Preference fields stored on the account row.
_ACCOUNT_FIELDS: frozenset[str] = frozenset({"theme", "accent_color", "language", "timezone"})

#: Preference fields stored on the settings row.
_SETTINGS_FIELDS: frozenset[str] = frozenset(
    {
        "sidebar_collapsed",
        "animations_enabled",
        "notifications_enabled",
        "sound_enabled",
        "image_quality",
        "search_radius_meters",
        "ai_model",
    }
)

#: Changes worth telling the user about, and what to call the event.
_ANNOUNCED: dict[str, tuple[NotificationType, ActivityType]] = {
    "theme": (NotificationType.THEME_CHANGED, ActivityType.THEME_CHANGED),
    "accent_color": (NotificationType.ACCENT_CHANGED, ActivityType.ACCENT_CHANGED),
}


class SettingsService(BaseService):
    """Reads and writes a user's preferences and onboarding state."""

    def __init__(
        self,
        *,
        users: UserRepository,
        settings_repo: UserSettingsRepository,
        config: Settings | None = None,
    ) -> None:
        """Bind the repositories holding the two halves of the preferences.

        Args:
            users: Repository over accounts.
            settings_repo: Repository over the settings rows.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(session=users.session, config=config)
        self.users = users
        self.settings_repo = settings_repo

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    async def get(self, user: User) -> dict[str, Any]:
        """Return every preference an account holds, from both tables.

        A row is created on first read rather than left absent, so callers
        never have to reason about a half-populated settings object.

        Args:
            user: Account to read preferences for.

        Returns:
            The merged preferences.
        """
        row = await self.settings_repo.get_or_create(user.id)
        return self._merge(user, row)

    async def update(self, user: User, changes: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Apply a partial preference update.

        Only the keys actually present are applied, so a client sending one
        toggle does not reset the rest to their defaults.

        Args:
            user: Account to update.
            changes: Field/value pairs from the request, already validated.

        Returns:
            The merged preferences and the names of the fields that changed.

        Raises:
            ValueError: If a change targets a field this service does not own,
                which means the schema and this module have drifted apart.
        """
        row = await self.settings_repo.get_or_create(user.id)

        account_changes = {k: v for k, v in changes.items() if k in _ACCOUNT_FIELDS}
        settings_changes = {k: v for k, v in changes.items() if k in _SETTINGS_FIELDS}

        unknown = set(changes) - _ACCOUNT_FIELDS - _SETTINGS_FIELDS
        if unknown:
            raise ValueError(f"Unknown preference field(s): {', '.join(sorted(unknown))}")

        changed = [
            field
            for field, value in changes.items()
            if getattr(user if field in _ACCOUNT_FIELDS else row, field) != value
        ]

        if account_changes:
            await self.users.update(user, **account_changes)
        if settings_changes:
            await self.settings_repo.update(row, **settings_changes)

        if changed:
            self.log.info("Updated preferences {} for account {}", changed, user.id)
        return self._merge(user, row), changed

    def announcements(self, changed: list[str]) -> list[tuple[NotificationType, ActivityType]]:
        """Return the events worth recording for a set of changes.

        Args:
            changed: Names of the fields that changed.

        Returns:
            One notification/activity pair per announced field.
        """
        return [_ANNOUNCED[field] for field in changed if field in _ANNOUNCED]

    # ------------------------------------------------------------------
    # Onboarding
    # ------------------------------------------------------------------
    async def onboarding_status(self, user: User) -> dict[str, Any]:
        """Return whether the first-run flow still needs to be shown.

        Args:
            user: Account to inspect.

        Returns:
            The flag and the steps a client should walk through.
        """
        return {
            "completed": user.onboarding_completed,
            "steps": self._onboarding_steps(),
        }

    async def complete_onboarding(self, user: User) -> dict[str, Any]:
        """Mark the first-run flow as finished.

        Idempotent: completing an already-completed flow is not an error, so a
        client that retries a flaky request does not have to special-case it.

        Args:
            user: Account to update.

        Returns:
            The onboarding status, now completed.
        """
        if not user.onboarding_completed:
            await self.users.complete_onboarding(user)
            self.log.info("Account {} completed onboarding", user.id)
        return await self.onboarding_status(user)

    # ------------------------------------------------------------------
    # Application configuration
    # ------------------------------------------------------------------
    def app_config(self) -> dict[str, Any]:
        """Return the deployment configuration a client may safely see.

        Deliberately hand-picked rather than derived from the settings object:
        an allow-list cannot leak a credential when a new setting is added,
        whereas a deny-list eventually will.

        Returns:
            The public configuration.
        """
        config = self.settings
        return {
            "app_name": config.APP_NAME,
            "version": config.APP_VERSION,
            "environment": config.APP_ENV.value,
            "api_prefix": config.API_V1_PREFIX,
            "max_upload_size_mb": config.max_upload_size_mb,
            "supported_languages": list(SUPPORTED_LANGUAGES),
            "supported_themes": [theme.value for theme in Theme],
            "supported_accent_colors": list(SUPPORTED_ACCENT_COLORS),
            "image_quality_options": [quality.value for quality in ImageQuality],
            "default_search_radius_meters": DEFAULT_SEARCH_RADIUS_METERS,
            "min_search_radius_meters": MIN_SEARCH_RADIUS_METERS,
            "max_search_radius_meters": MAX_SEARCH_RADIUS_METERS,
            "features": {
                "ai_chat": config.ai_enabled,
                "web_search": config.search_enabled,
                "maps": True,
                "image_generation": True,
                "streaming": config.GROQ_STREAMING_ENABLED,
            },
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _merge(user: User, row: UserSettings) -> dict[str, Any]:
        """Combine both halves of the preferences into one mapping."""
        return {
            "theme": user.theme,
            "accent_color": user.accent_color or DEFAULT_ACCENT_COLOR,
            "language": user.language,
            "timezone": user.timezone,
            "sidebar_collapsed": row.sidebar_collapsed,
            "animations_enabled": row.animations_enabled,
            "notifications_enabled": row.notifications_enabled,
            "sound_enabled": row.sound_enabled,
            "image_quality": row.image_quality,
            "search_radius_meters": row.search_radius_meters,
            "ai_model": row.ai_model,
        }

    @staticmethod
    def _onboarding_steps() -> list[dict[str, str]]:
        """Return the first-run steps a client walks a new user through."""
        return [
            {
                "key": "profile",
                "title": "Tell us who you are",
                "description": "Add your name and a picture so the assistant can address you.",
            },
            {
                "key": "preferences",
                "title": "Make it yours",
                "description": "Pick a theme, an accent colour and your language.",
            },
            {
                "key": "location",
                "title": "Set your city",
                "description": "Used to put nearby places and local listings first.",
            },
            {
                "key": "explore",
                "title": "Ask something",
                "description": "Try a question, a property search or a place near you.",
            },
        ]


__all__ = ["SettingsService"]
