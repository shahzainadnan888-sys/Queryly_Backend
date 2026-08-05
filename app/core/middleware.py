"""HTTP middleware stack: request ids, timing, access logs and hardening."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Final

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import Settings, settings
from app.core.constants import (
    API_VERSION_HEADER,
    CORRELATION_ID_HEADER,
    GZIP_MINIMUM_SIZE,
    LOG_EXCLUDED_PATHS,
    PROCESS_TIME_HEADER,
    RATE_LIMIT_LIMIT_HEADER,
    RATE_LIMIT_REMAINING_HEADER,
    RATE_LIMIT_RESET_HEADER,
    REQUEST_ID_HEADER,
    RETRY_AFTER_HEADER,
)
from app.core.logging import bind_request_id, get_logger
from app.core.observability import MetricsMiddleware, RateLimitMiddleware
from app.core.security import build_security_headers

log = get_logger(__name__)

RequestResponseCall = Callable[[Request], Awaitable[Response]]

#: Wildcard origins cannot be combined with credentialed CORS requests.
_WILDCARD: Final[str] = "*"


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Assign a request id to every request and expose it downstream.

    An inbound ``X-Request-ID`` (or ``X-Correlation-ID``) header is honoured so
    that ids propagate across service boundaries; otherwise a UUID4 is minted.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Bind the request id to the context and echo it on the response."""
        request_id = (
            request.headers.get(REQUEST_ID_HEADER)
            or request.headers.get(CORRELATION_ID_HEADER)
            or str(uuid.uuid4())
        )
        request.state.request_id = request_id
        bind_request_id(request_id)

        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response


class TimingMiddleware(BaseHTTPMiddleware):
    """Measure wall-clock handling time and expose it as a response header."""

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Time the downstream call and annotate the response."""
        started = time.perf_counter()
        request.state.started_at = started

        response = await call_next(request)

        elapsed_ms = (time.perf_counter() - started) * 1000
        request.state.process_time_ms = elapsed_ms
        response.headers[PROCESS_TIME_HEADER] = f"{elapsed_ms:.2f}"
        return response


class LoggingMiddleware(BaseHTTPMiddleware):
    """Emit one structured access-log line per request."""

    def __init__(self, app: FastAPI, config: Settings | None = None) -> None:
        """Store the settings used to decide what gets logged."""
        super().__init__(app)
        self._settings = config or settings

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Log the request/response pair, including failures."""
        path = request.url.path
        skip = path in LOG_EXCLUDED_PATHS
        started = time.perf_counter()

        if not skip:
            log.info(
                "--> {} {}{}",
                request.method,
                path,
                f"?{request.url.query}" if request.url.query else "",
            )

        try:
            response = await call_next(request)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000
            log.opt(exception=exc).error(
                "<-- {} {} failed after {:.2f}ms: {}",
                request.method,
                path,
                elapsed_ms,
                type(exc).__name__,
            )
            raise

        if skip:
            return response

        elapsed_ms = (time.perf_counter() - started) * 1000
        status_code = response.status_code
        level = "ERROR" if status_code >= 500 else "WARNING" if status_code >= 400 else "INFO"
        if level == "INFO" and elapsed_ms >= self._settings.SLOW_REQUEST_MS:
            level = "WARNING"

        log.log(
            level,
            "<-- {} {} {} {:.2f}ms",
            request.method,
            path,
            response.status_code,
            elapsed_ms,
        )
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply hardened security headers to every response."""

    def __init__(self, app: FastAPI, config: Settings | None = None) -> None:
        """Pre-compute the header set for the active environment."""
        super().__init__(app)
        self._settings = config or settings
        self._headers = build_security_headers(self._settings)

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Merge the security headers into the downstream response."""
        response = await call_next(request)
        for header, value in self._headers.items():
            response.headers.setdefault(header, value)
        response.headers.setdefault(API_VERSION_HEADER, self._settings.APP_VERSION)
        return response


def _cors_allow_credentials(config: Settings) -> bool:
    """Return whether credentialed CORS may be enabled for this origin policy.

    Browsers reject ``Access-Control-Allow-Origin: *`` together with
    credentials, so the flag is forced off for wildcard configurations.
    """
    if _WILDCARD in config.CORS_ORIGINS:
        return False
    return config.CORS_ALLOW_CREDENTIALS


def register_middleware(app: FastAPI, config: Settings | None = None) -> None:
    """Install the full middleware stack on ``app``.

    Starlette executes middleware in reverse registration order, so the last
    registered middleware runs first. Request ids are therefore registered last
    and are available to every other layer.

    Args:
        app: Application instance to configure.
        config: Settings instance. Defaults to the global singleton.
    """
    config = config or settings

    app.add_middleware(GZipMiddleware, minimum_size=GZIP_MINIMUM_SIZE)
    app.add_middleware(SecurityHeadersMiddleware, config=config)  # type: ignore[arg-type]

    if _WILDCARD not in config.ALLOWED_HOSTS:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.ALLOWED_HOSTS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_credentials=_cors_allow_credentials(config),
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            REQUEST_ID_HEADER,
            PROCESS_TIME_HEADER,
            API_VERSION_HEADER,
            RATE_LIMIT_LIMIT_HEADER,
            RATE_LIMIT_REMAINING_HEADER,
            RATE_LIMIT_RESET_HEADER,
            RETRY_AFTER_HEADER,
        ],
        max_age=600,
    )

    # Rate limiting sits below the logging layer so a rejection is still logged
    # and still carries a request id, but above everything that would cost a
    # database round trip.
    app.add_middleware(RateLimitMiddleware, config=config)  # type: ignore[arg-type]
    app.add_middleware(MetricsMiddleware, config=config)  # type: ignore[arg-type]
    app.add_middleware(LoggingMiddleware, config=config)  # type: ignore[arg-type]
    app.add_middleware(TimingMiddleware)
    app.add_middleware(RequestIDMiddleware)

    log.debug(
        "Middleware stack registered (rate_limit={}, metrics={})",
        config.RATE_LIMIT_ENABLED,
        config.METRICS_ENABLED,
    )


__all__ = [
    "LoggingMiddleware",
    "MetricsMiddleware",
    "RateLimitMiddleware",
    "RequestIDMiddleware",
    "SecurityHeadersMiddleware",
    "TimingMiddleware",
    "register_middleware",
]
