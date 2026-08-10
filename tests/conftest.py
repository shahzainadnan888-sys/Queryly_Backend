"""Shared pytest fixtures.

The suite exercises the API surface without requiring a live PostgreSQL or
Redis instance: the lifespan is bypassed and the health managers are replaced
with in-memory doubles.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.core.constants import HealthStatus
from app.core.dependencies import get_health_service
from app.schemas.health import ComponentHealth, HealthCheck
from app.services.health_service import HealthService


class StubHealthService(HealthService):
    """Health service reporting healthy dependencies without touching them."""

    async def check(self, *, include_dependencies: bool = True) -> HealthCheck:
        """Return a synthetic, always-healthy report."""
        components = [self._application_component()]
        if include_dependencies:
            components += [
                ComponentHealth(
                    name=name, status=HealthStatus.HEALTHY, latency_ms=0.1, details={"stub": True}
                )
                for name in ("database", "redis")
            ]
        return HealthCheck(
            status=HealthStatus.HEALTHY,
            app_name=self.settings.APP_NAME,
            version=self.settings.APP_VERSION,
            environment=self.settings.APP_ENV.value,
            uptime_seconds=self.uptime_seconds(),
            components=components,
        )


@pytest.fixture(autouse=True)
def no_outbound_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop any test from queuing a message for real delivery.

    ``queue`` resolves ``deliver`` from the dispatcher's module globals when it
    runs, so replacing it there covers every route without each test module
    having to know which endpoints send mail.

    This is a floor, not a fixture to assert against: it is applied before the
    module-level recorders, which patch the same name afterwards and therefore
    win. What it guarantees is that a module which never thought about email —
    and there are several that register accounts — cannot reach a provider, and
    cannot fire a background task against a transaction the test is about to
    roll back.

    The transports themselves are deliberately left alone: the unit tests drive
    them against mock transports on purpose, and blanking their ``send`` here
    would remove the thing those tests exist to exercise.
    """

    async def drop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("app.services.email_dispatcher.deliver", drop)


@pytest.fixture(scope="session")
def settings() -> Settings:
    """Return the settings singleton used by the test suite."""
    return get_settings()


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    """Return an application instance with stubbed infrastructure."""
    from app.main import create_application

    application = create_application(settings)
    application.dependency_overrides[get_health_service] = lambda: StubHealthService(
        config=settings
    )
    yield application
    application.dependency_overrides.clear()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Return an HTTP client bound to the app, bypassing the lifespan."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


def assert_envelope(payload: dict[str, Any], *, success: bool = True) -> dict[str, Any]:
    """Assert that ``payload`` follows the standard envelope and return it.

    Args:
        payload: Decoded JSON response body.
        success: Expected value of the ``success`` flag.

    Returns:
        The validated payload.
    """
    assert set(payload) >= {"success", "message", "data", "meta"}
    assert payload["success"] is success
    assert isinstance(payload["message"], str)
    assert isinstance(payload["meta"], dict)
    return payload
