"""Application factory, lifespan management and ASGI entrypoint.

Run locally with::

    uv run uvicorn app.main:app --reload
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.staticfiles import StaticFiles

from app.api.v1.router import api_router, root_router
from app.core.config import AppEnv, Settings, settings
from app.core.constants import OPENAPI_TAGS, Tags
from app.core.database import close_database, db_manager, init_database
from app.core.dependencies import HealthServiceDep
from app.core.exceptions import register_exception_handlers
from app.core.logging import get_logger, setup_logging
from app.core.middleware import register_middleware
from app.core.redis import close_redis, init_redis, redis_manager
from app.core.startup import check_configuration, log_report
from app.schemas.health import ServiceInfo
from app.schemas.response import APIResponse
from app.services.groq_service import close_groq, groq_service, init_groq
from app.services.image_providers import close_image_providers
from app.services.overpass_service import close_maps, init_maps, overpass_service
from app.services.tavily_service import close_search, init_search, tavily_service
from app.utils.response import success_response

setup_logging(settings)
log = get_logger(__name__)

DESCRIPTION = """
**Queryly** is an AI-powered search platform: a conversational assistant that
decides for itself when a question needs the live web or a real place on a map,
and answers from what it finds.

### What it does

| Area | Endpoints | What happens |
| ---- | --------- | ------------ |
| **Chat** | `/chat`, `/chat/stream` | A completion, whole or streamed, kept as a conversation |
| **Web search** | `/search`, `/search/stream` | Searched only when needed, and cited |
| **Maps** | `/location/*` | Geocoding, reverse geocoding and nearby businesses over OpenStreetMap |
| **Favourites** | `/favorites` | Save a place, a search, a conversation |
| **Dashboard** | `/dashboard` | One request answering "what have I been doing here" |
| **Accounts** | `/auth/*`, `/users/*` | Registration, tokens, profile and account lifecycle |
| **Operations** | `/system/*`, `/admin/*` | Metrics, cache state, health and moderation |

### Authentication

Register or sign in, then send the access token as a bearer credential:

```bash
curl -X POST "$API/api/v1/auth/register" -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","username":"you","password":"Str0ng!Passw0rd"}'

curl "$API/api/v1/users/me" -H "Authorization: Bearer $ACCESS_TOKEN"
```

Access tokens are short-lived; exchange the refresh token at
`POST /auth/refresh` to get a new pair. Refreshing **rotates**: the presented
refresh token is revoked as the new pair is issued, so a stolen token stops
working the moment the legitimate holder refreshes.

In Swagger UI, use **Authorize** and paste the access token.

### Response envelope

Every endpoint answers with the same structure:

```json
{"success": true, "message": "...", "data": {}, "meta": {}}
```

Errors keep the shape, with `success: false`, a `null` `data` and a
machine-readable code:

```json
{
  "success": false,
  "message": "Too many requests. Please slow down and retry shortly.",
  "data": null,
  "meta": {
    "request_id": "0f5c…",
    "error": {"code": "too_many_requests", "message": "…", "details": {"limit": 20}}
  }
}
```

Paginated endpoints add `meta.pagination` with `page`, `page_size`,
`total_items` and `total_pages`.

### Rate limits

Every request is counted per address and, once signed in, per account —
per minute and per hour. Responses carry `X-RateLimit-Limit`,
`X-RateLimit-Remaining` and `X-RateLimit-Reset`; a `429` also carries
`Retry-After`. The endpoints that spend money upstream (chat, search, maps)
have a tighter allowance than the rest.

### Streaming

`/chat/stream` and `/search/stream` answer `text/event-stream`. Each line is
`data: <json>` carrying an `event` field, and the stream closes with
`data: [DONE]`. Disconnecting stops generation.

### Correlation

Each request is tagged with an `X-Request-ID` header (echoed from the caller
when supplied) which also appears in `meta.request_id` and in every log line —
quote it in a bug report and the whole request can be found.
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown of every external resource.

    The configuration is checked first, before anything connects: a production
    deployment with a placeholder secret or rate limiting switched off should
    fail in the first ten lines of the log, not from a support ticket. Outside
    production the same findings are warnings, because a developer running
    without an AI key is not misconfigured.

    Connectivity failures are never fatal. A dependency that is briefly down
    leaves the service up and reporting itself degraded through
    ``/api/v1/health``, which an orchestrator can act on — a crash loop helps
    nobody.

    Shutdown runs in the reverse order: upstream clients first, so no new work
    is issued, then the datastores, so nothing tries to record the result of a
    call into a connection that has already closed.

    Args:
        app: The application being started.

    Yields:
        Control back to the ASGI server while the application serves traffic.

    Raises:
        RuntimeError: If a production deployment is misconfigured.
    """
    config: Settings = app.state.settings
    log.info("Starting {} v{} [{}]", config.APP_NAME, config.APP_VERSION, config.APP_ENV.value)

    report = check_configuration(config)
    log_report(report, config)
    if report.fatal and config.APP_ENV is AppEnv.PRODUCTION:
        summary = "; ".join(result.message for result in report.fatal)
        raise RuntimeError(f"Refusing to start with an unsafe configuration: {summary}")

    # Each dependency is started independently and its failure is logged
    # rather than raised: the service stays up and reports the broken component
    # through /health, so an orchestrator can tell a crash from a degradation.
    try:
        await init_database()
    except Exception as exc:
        log.opt(exception=exc).error("Database initialisation failed")

    try:
        await init_redis()
    except Exception as exc:
        log.opt(exception=exc).error("Redis initialisation failed")

    try:
        await init_groq()
    except Exception as exc:
        log.opt(exception=exc).error("AI provider initialisation failed")

    try:
        await init_search()
    except Exception as exc:
        log.opt(exception=exc).error("Search provider initialisation failed")

    try:
        await init_maps()
    except Exception as exc:
        log.opt(exception=exc).error("Map provider initialisation failed")

    log.info(
        "Startup complete (database={}, redis={}, ai={}, search={}, maps={})",
        db_manager.is_connected,
        redis_manager.is_connected,
        groq_service.is_available,
        tavily_service.is_available,
        overpass_service.is_available,
    )

    try:
        yield
    finally:
        # Reverse order, and each close guarded: one client failing to shut
        # down cleanly must not strand the connections after it. A shutdown
        # that half-completes leaves sockets open until the process is killed.
        log.info("Shutting down {}", config.APP_NAME)
        for name, close in (
            ("images", close_image_providers),
            ("maps", close_maps),
            ("search", close_search),
            ("ai", close_groq),
            ("redis", close_redis),
            ("database", close_database),
        ):
            try:
                await close()
            except Exception as exc:
                log.opt(exception=exc).error("Closing the {} client failed", name)
        log.info("Shutdown complete")


def mount_media(app: FastAPI, config: Settings) -> None:
    """Serve locally stored uploads under the configured media prefix.

    This exists only for the local storage backend. Once uploads move to S3 or
    Cloudinary the files are served by that provider and this mount becomes a
    no-op that can be dropped — no other code depends on it.

    Args:
        app: Application to mount the directory on.
        config: Settings carrying the media root and URL prefix.
    """
    config.MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
    app.mount(
        config.MEDIA_URL_PREFIX,
        StaticFiles(directory=config.MEDIA_ROOT),
        name="media",
    )
    log.debug("Serving {} from {}", config.MEDIA_URL_PREFIX, config.MEDIA_ROOT)


def custom_openapi(app: FastAPI) -> dict[str, Any]:
    """Build and cache the OpenAPI schema with platform-level metadata.

    Args:
        app: Application whose schema is generated.

    Returns:
        The OpenAPI document.
    """
    if app.openapi_schema:
        return app.openapi_schema

    config: Settings = app.state.settings
    schema = get_openapi(
        title=config.APP_NAME,
        version=config.APP_VERSION,
        description=DESCRIPTION,
        routes=app.routes,
        tags=OPENAPI_TAGS,
    )
    schema["info"]["contact"] = {"name": "Queryly Engineering"}
    schema["info"]["x-environment"] = config.APP_ENV.value
    schema["servers"] = [{"url": "/", "description": "Current deployment"}]

    app.openapi_schema = schema
    return schema


def create_application(config: Settings | None = None) -> FastAPI:
    """Build a fully configured application instance.

    Args:
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The configured :class:`FastAPI` application.
    """
    config = config or settings

    app = FastAPI(
        title=config.APP_NAME,
        version=config.APP_VERSION,
        description=DESCRIPTION,
        docs_url=config.docs_url,
        redoc_url=config.redoc_url,
        openapi_url=config.openapi_url,
        openapi_tags=OPENAPI_TAGS,
        lifespan=lifespan,
        debug=config.DEBUG,
        swagger_ui_parameters={
            "docExpansion": "none",
            "defaultModelsExpandDepth": 0,
            "displayRequestDuration": True,
            "persistAuthorization": True,
            "tryItOutEnabled": True,
        },
    )
    app.state.settings = config

    register_middleware(app, config)
    register_exception_handlers(app)
    mount_media(app, config)
    app.include_router(root_router, prefix=config.API_V1_PREFIX)
    app.include_router(api_router, prefix=config.API_V1_PREFIX)

    @app.get(
        "/",
        response_model=APIResponse[ServiceInfo],
        tags=[Tags.SYSTEM.value],
        summary="Service root",
        description="Returns service identity, environment and documentation entrypoints.",
    )
    async def service_root(service: HealthServiceDep) -> APIResponse[ServiceInfo]:
        """Return the service identity payload."""
        return success_response(
            service.service_info(), message=f"{config.APP_NAME} API is running."
        )

    app.openapi = lambda: custom_openapi(app)  # type: ignore[method-assign]

    log.info("Application configured (prefix={})", config.API_V1_PREFIX)
    return app


#: ASGI application consumed by uvicorn.
app: FastAPI = create_application()


__all__ = ["app", "create_application", "lifespan"]
