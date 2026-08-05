"""Middleware that measures traffic and defends the service from it.

Two layers, in this order on the way in:

``RateLimitMiddleware`` counts every request against the calling address and
rejects the excess with a 429 that says exactly when to come back. It runs
before anything expensive so a rejected request costs one Redis ``INCR`` rather
than a database round trip. Signed-in callers are additionally limited per
account by a dependency on the routers that cost an upstream call — an address
is a rough identity, and one office behind one NAT should not share a budget.

``MetricsMiddleware`` records what happened once the response exists: duration,
status, and whether it crossed the slow threshold. Routes are recorded by their
*template* (``/api/v1/chat/conversations/{conversation_id}``) rather than by the
concrete path, so a thousand conversations produce one row of metrics instead of
a thousand.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match, Route

from app.core.config import Settings, settings
from app.core.constants import (
    RATE_LIMIT_EXEMPT_PATHS,
    RETRY_AFTER_HEADER,
    RateLimitSubject,
)
from app.core.exceptions import TooManyRequestsError, error_response
from app.core.logging import get_logger
from app.core.rate_limit import RateLimiter, client_address, rate_limiter
from app.services.metrics_service import MetricsService, metrics

log = get_logger(__name__)

RequestResponseCall = Callable[[Request], Awaitable[Response]]


def route_template(request: Request) -> str:
    """Return the matched route template, falling back to the raw path.

    Metrics and rate-limit counters are keyed by this, so it must collapse
    ``/conversations/<uuid>`` into ``/conversations/{conversation_id}``: keying
    on concrete paths would grow both without bound and make a per-endpoint
    limit meaningless.

    The router is walked rather than read out of the scope, because the same
    answer has to come back at two different moments: the rate limiter asks
    *before* routing, the metrics recorder *after*. The walk covers both plain
    Starlette routes and the router objects FastAPI creates for an included
    router, and it yields the full path — the match recorded in the scope is
    relative to its mount, so ``/users/me`` and ``/api/v1/users/me`` would
    otherwise be counted as two different endpoints.

    Args:
        request: The request being handled.

    Returns:
        A path with its parameters left as placeholders.
    """
    method = request.method
    path = request.url.path

    for route in getattr(request.app, "routes", []):
        if isinstance(route, Route):
            match, _ = route.matches(request.scope)
            if match is Match.FULL:
                return route.path
            continue

        template = _match_included_router(route, method=method, path=path)
        if template is not None:
            return template

    matched = request.scope.get("route")
    if matched is not None and getattr(matched, "path", None):
        return f"{request.scope.get('root_path', '')}{matched.path}"
    return path


def _match_included_router(router: object, *, method: str, path: str) -> str | None:
    """Return the template a nested router matches, if any.

    FastAPI keeps an included router as one object rather than flattening its
    routes onto the application, so a plain scan over ``app.routes`` never sees
    the endpoints inside it. The router exposes each endpoint's compiled regex
    and its template, which is what is matched here.

    Args:
        router: A candidate entry from ``app.routes``.
        method: HTTP method of the request.
        path: Concrete request path.

    Returns:
        The matching template, or ``None`` when this router does not own the
        path.
    """
    contexts = getattr(router, "effective_route_contexts", None)
    if contexts is None:
        return None

    try:
        candidates = contexts() if callable(contexts) else contexts
        for context in candidates:
            regex = getattr(context, "path_regex", None)
            template = getattr(context, "path_format", None)
            if regex is None or template is None or not regex.match(path):
                continue
            methods = getattr(context, "methods", None)
            if methods and method not in methods:
                continue
            return str(template)
    except Exception as exc:
        # Metrics must never break a request; an unresolved template is a
        # cosmetic loss, a raised exception here would not be.
        log.debug("Could not resolve a route template: {}", type(exc).__name__)
    return None


class MetricsMiddleware(BaseHTTPMiddleware):
    """Records request counts, durations and slow requests."""

    def __init__(
        self,
        app: FastAPI,
        config: Settings | None = None,
        recorder: MetricsService | None = None,
    ) -> None:
        """Store the settings and registry used for recording."""
        super().__init__(app)
        self._settings = config or settings
        self._metrics = recorder or metrics

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Time the downstream call and record its outcome.

        A request that raises is recorded as a 500 before the exception
        continues on to the handlers: an endpoint that only ever fails would
        otherwise be invisible in the metrics.
        """
        if not self._settings.METRICS_ENABLED:
            return await call_next(request)

        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            self._record(request, status_code=500, started=started)
            raise

        self._record(request, status_code=response.status_code, started=started)
        return response

    def _record(self, request: Request, *, status_code: int, started: float) -> None:
        """Record one finished request."""
        duration_ms = (time.perf_counter() - started) * 1000
        is_slow = self._metrics.record_request(
            method=request.method,
            path=route_template(request),
            status_code=status_code,
            duration_ms=duration_ms,
            slow_threshold_ms=self._settings.SLOW_REQUEST_MS,
            request_id=getattr(request.state, "request_id", None),
        )
        if is_slow:
            log.warning(
                "Slow request: {} {} took {:.0f}ms (threshold {:.0f}ms)",
                request.method,
                request.url.path,
                duration_ms,
                self._settings.SLOW_REQUEST_MS,
            )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Enforces the per-address allowance before a request reaches a route."""

    def __init__(
        self,
        app: FastAPI,
        config: Settings | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        """Store the settings and limiter used for enforcement."""
        super().__init__(app)
        self._settings = config or settings
        self._limiter = limiter or rate_limiter

    async def dispatch(self, request: Request, call_next: RequestResponseCall) -> Response:
        """Count the request, rejecting it once the address is over budget."""
        if not self._settings.RATE_LIMIT_ENABLED or self._exempt(request):
            return await call_next(request)

        address = client_address(
            forwarded_for=request.headers.get("x-forwarded-for"),
            real_ip=request.headers.get("x-real-ip"),
            peer=request.client.host if request.client else None,
            trust_proxy=self._settings.RATE_LIMIT_TRUST_PROXY_HEADERS,
        )
        endpoint = route_template(request)
        result = await self._limiter.check(
            subject=address,
            subject_kind=RateLimitSubject.IP,
            endpoint=endpoint,
        )
        request.state.rate_limit = result

        if not result.allowed:
            # Built rather than raised: an exception from a middleware bypasses
            # the application's exception handlers and would surface as a 500.
            return error_response(
                TooManyRequestsError(
                    f"Too many requests from this address. "
                    f"Retry in {result.retry_after} second(s).",
                    headers={RETRY_AFTER_HEADER: str(result.retry_after), **result.headers()},
                    details={
                        "limit": result.limit,
                        "window": result.window.value,
                        "scope": result.scope,
                    },
                )
            )

        response = await call_next(request)
        for header, value in result.headers().items():
            response.headers.setdefault(header, value)
        return response

    def _exempt(self, request: Request) -> bool:
        """Whether this path is never rate limited."""
        path = request.url.path
        if path in RATE_LIMIT_EXEMPT_PATHS:
            return True
        return path.startswith(self._settings.MEDIA_URL_PREFIX)


__all__ = ["MetricsMiddleware", "RateLimitMiddleware", "route_template"]
