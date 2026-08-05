"""API skeleton tests: envelope shape, health endpoints and error handling."""

from __future__ import annotations

from fastapi import FastAPI
from httpx import AsyncClient

from app.core.config import Settings
from app.core.constants import PROCESS_TIME_HEADER, REQUEST_ID_HEADER
from app.core.dependencies import PaginationDep
from tests.conftest import assert_envelope


async def test_service_root_returns_envelope(client: AsyncClient, settings: Settings) -> None:
    """The root endpoint answers with the standard envelope."""
    response = await client.get("/")

    assert response.status_code == 200
    body = assert_envelope(response.json())
    assert body["data"]["app_name"] == settings.APP_NAME
    assert body["data"]["version"] == settings.APP_VERSION


async def test_api_root(client: AsyncClient, settings: Settings) -> None:
    """The versioned root endpoint exposes the health entrypoint."""
    response = await client.get(f"{settings.API_V1_PREFIX}")

    assert response.status_code == 200
    body = assert_envelope(response.json())
    assert body["data"]["health_url"] == f"{settings.API_V1_PREFIX}/health"


async def test_health_reports_all_components(client: AsyncClient, settings: Settings) -> None:
    """The health endpoint reports application, database and cache health."""
    response = await client.get(f"{settings.API_V1_PREFIX}/health")

    assert response.status_code == 200
    body = assert_envelope(response.json())
    assert body["data"]["status"] == "healthy"
    assert {component["name"] for component in body["data"]["components"]} == {
        "application",
        "database",
        "redis",
    }


async def test_liveness_probe(client: AsyncClient, settings: Settings) -> None:
    """The liveness probe answers without touching any dependency."""
    response = await client.get(f"{settings.API_V1_PREFIX}/health/live")

    assert response.status_code == 200
    assert assert_envelope(response.json())["data"]["status"] == "healthy"


async def test_readiness_probe(client: AsyncClient, settings: Settings) -> None:
    """The readiness probe succeeds when every dependency is healthy."""
    response = await client.get(f"{settings.API_V1_PREFIX}/health/ready")

    assert response.status_code == 200
    assert assert_envelope(response.json())["data"]["status"] == "healthy"


async def test_version_endpoint(client: AsyncClient, settings: Settings) -> None:
    """The version endpoint reports application and runtime versions."""
    response = await client.get(f"{settings.API_V1_PREFIX}/version")

    assert response.status_code == 200
    data = assert_envelope(response.json())["data"]
    assert data["api_version"] == "v1"
    assert data["version"] == settings.APP_VERSION


async def test_request_id_and_timing_headers(client: AsyncClient) -> None:
    """Every response carries correlation and timing headers."""
    response = await client.get("/")

    assert response.headers[REQUEST_ID_HEADER]
    assert float(response.headers[PROCESS_TIME_HEADER]) >= 0
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_inbound_request_id_is_preserved(client: AsyncClient) -> None:
    """An inbound correlation id propagates to the response and the envelope."""
    request_id = "11111111-2222-3333-4444-555555555555"

    response = await client.get("/", headers={REQUEST_ID_HEADER: request_id})

    assert response.headers[REQUEST_ID_HEADER] == request_id
    assert response.json()["meta"]["request_id"] == request_id


async def test_unknown_route_uses_error_envelope(client: AsyncClient) -> None:
    """404 responses follow the standard error envelope."""
    response = await client.get("/does-not-exist")

    assert response.status_code == 404
    body = assert_envelope(response.json(), success=False)
    assert body["data"] is None
    assert body["meta"]["error"]["code"] == "not_found"


async def test_validation_error_envelope(app: FastAPI, client: AsyncClient) -> None:
    """Invalid query parameters yield a 422 error envelope with field details."""

    @app.get("/_test/paginated")
    async def paginated(pagination: PaginationDep) -> dict[str, int]:
        """Echo the validated pagination parameters."""
        return {"page": pagination.page, "page_size": pagination.page_size}

    ok = await client.get("/_test/paginated", params={"page": 2, "page_size": 5})
    assert ok.status_code == 200
    assert ok.json() == {"page": 2, "page_size": 5}

    response = await client.get("/_test/paginated", params={"page": 0})

    assert response.status_code == 422
    body = assert_envelope(response.json(), success=False)
    error = body["meta"]["error"]
    assert error["code"] == "validation_error"
    assert error["details"][0]["field"] == "query.page"


async def test_openapi_schema_is_served(app: FastAPI, client: AsyncClient) -> None:
    """The OpenAPI document exposes the documented tags."""
    response = await client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == app.state.settings.APP_NAME
    assert {tag["name"] for tag in schema["tags"]} == {
        "System",
        "Health",
        "Meta",
        "Authentication",
        "Users",
        "Administration",
        "AI Chat",
        "Web Search",
        "Maps & Places",
        "Operations",
        "Favourites",
        "Dashboard",
    }
