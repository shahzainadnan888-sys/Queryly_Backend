"""Tests for settings parsing and derived connection values."""

from __future__ import annotations

import pytest

from app.core.config import AppEnv, Settings

#: A 40-character key, long enough for HS256.
_STRONG_KEY = "a" * 40

_BASE_ENV: dict[str, str] = {
    "SECRET_KEY": "unit-test-secret-key",
    "DATABASE_URL": "postgresql://user:pass@db.example.com/queryly",
    "REDIS_URL": "redis://default:token@cache.example.com:6379",
}


def _settings(**overrides: str) -> Settings:
    """Build a Settings instance from explicit values, ignoring the .env file."""
    return Settings(_env_file=None, **(_BASE_ENV | overrides))  # type: ignore[arg-type]


class TestDatabaseUrlNormalisation:
    """The libpq URL must be translated for the asyncpg driver."""

    def test_driver_is_rewritten(self) -> None:
        assert _settings().async_database_url.startswith("postgresql+asyncpg://")

    def test_libpq_only_parameters_are_stripped(self) -> None:
        config = _settings(
            DATABASE_URL=(
                "postgresql://user:pass@ep-1-pooler.neon.tech/neondb"
                "?sslmode=require&channel_binding=require&application_name=queryly"
            )
        )

        url = config.async_database_url

        assert "sslmode" not in url
        assert "channel_binding" not in url
        assert "application_name=queryly" in url

    def test_ssl_requirement_is_detected(self) -> None:
        config = _settings(
            DATABASE_URL="postgresql://user:pass@db.example.com/queryly?sslmode=require"
        )
        assert config.database_requires_ssl is True
        assert _settings().database_requires_ssl is False

    def test_pooler_endpoints_are_detected(self) -> None:
        config = _settings(DATABASE_URL="postgresql://user:pass@ep-1-pooler.neon.tech/neondb")
        assert config.database_uses_pgbouncer is True
        assert _settings().database_uses_pgbouncer is False

    def test_hosts_never_expose_credentials(self) -> None:
        config = _settings()
        assert config.database_host == "db.example.com"
        assert config.redis_host == "cache.example.com"


class TestSettingsParsing:
    """Environment parsing rules."""

    def test_csv_lists_are_split(self) -> None:
        config = _settings(CORS_ORIGINS="https://a.dev, https://b.dev")
        assert config.CORS_ORIGINS == ["https://a.dev", "https://b.dev"]

    def test_api_prefix_is_normalised(self) -> None:
        assert _settings(API_V1_PREFIX="api/v1/").API_V1_PREFIX == "/api/v1"

    def test_log_level_is_upper_cased(self) -> None:
        assert _settings(LOG_LEVEL="debug").LOG_LEVEL == "DEBUG"

    def test_production_hides_documentation(self) -> None:
        config = _settings(APP_ENV="production", SECRET_KEY=_STRONG_KEY)

        assert config.APP_ENV is AppEnv.PRODUCTION
        assert config.is_production is True
        assert config.docs_enabled is False
        assert config.docs_url is None
        assert config.redoc_url is None
        assert config.openapi_url is None

    def test_production_can_opt_into_documentation(self) -> None:
        """A deployment may publish its reference without changing anything else."""
        config = _settings(APP_ENV="production", SECRET_KEY=_STRONG_KEY, DOCS_ENABLED=True)

        assert config.is_production is True
        assert config.docs_enabled is True
        assert config.docs_url == "/docs"
        assert config.redoc_url == "/redoc"
        assert config.openapi_url == "/openapi.json"

    def test_documentation_can_be_switched_off_outside_production(self) -> None:
        config = _settings(APP_ENV="development", DOCS_ENABLED=False)

        assert config.is_production is False
        assert config.docs_enabled is False
        assert config.docs_url is None

    def test_documentation_defaults_to_on_outside_production(self) -> None:
        config = _settings(APP_ENV="development")

        assert config.docs_enabled is True
        assert config.docs_url == "/docs"

    def test_short_secret_key_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="SECRET_KEY"):
            _settings(SECRET_KEY="short")


class TestSigningKeyPolicy:
    """HS256 needs a 32-byte key; production refuses anything shorter."""

    def test_production_rejects_a_weak_signing_key(self) -> None:
        with pytest.raises(ValueError, match="at least 32 characters"):
            _settings(APP_ENV="production", SECRET_KEY="too-short-for-hs256")

    def test_production_accepts_a_strong_signing_key(self) -> None:
        assert (
            _settings(APP_ENV="production", SECRET_KEY=_STRONG_KEY).jwt_signing_key == _STRONG_KEY
        )

    def test_a_dedicated_jwt_secret_satisfies_the_rule(self) -> None:
        config = _settings(
            APP_ENV="production", SECRET_KEY="short-app-secret", JWT_SECRET=_STRONG_KEY
        )

        assert config.jwt_signing_key == _STRONG_KEY

    def test_development_tolerates_a_weak_key(self) -> None:
        assert _settings(SECRET_KEY="dev-secret").jwt_signing_key == "dev-secret"

    def test_jwt_secret_takes_precedence_over_the_app_secret(self) -> None:
        assert _settings(JWT_SECRET="dedicated-token-key").jwt_signing_key == "dedicated-token-key"

    def test_token_lifetimes_are_derived_in_seconds(self) -> None:
        config = _settings(
            ACCESS_TOKEN_EXPIRE_MINUTES="15",
            REFRESH_TOKEN_EXPIRE_DAYS="7",
            RESET_TOKEN_EXPIRE_MINUTES="20",
        )

        assert config.access_token_ttl_seconds == 900
        assert config.refresh_token_ttl_seconds == 604_800
        assert config.reset_token_ttl_seconds == 1_200
