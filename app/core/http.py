"""Outbound HTTP client construction.

Every upstream client in the application — Groq, Tavily, Nominatim, Overpass —
is built here so that connection limits, timeouts and transport retries are one
decision rather than four. A client built by this module keeps its connections
warm between calls, which removes a TLS handshake from the critical path of
almost every request the platform makes.

Clients are opened once at startup and closed at shutdown; nothing constructs a
client per request, because that is the surest way to exhaust a socket table
under load.
"""

from __future__ import annotations

from typing import Any, Final

import httpx

from app.core.config import Settings, settings
from app.core.logging import get_logger

log = get_logger(__name__)

#: Connection-pool timeout. A caller waiting this long for a *free connection*
#: is a sign the pool is too small; failing fast surfaces that instead of
#: hiding it as slowness.
_POOL_TIMEOUT_SECONDS: Final[float] = 5.0


def build_limits(config: Settings | None = None) -> httpx.Limits:
    """Return the shared connection-pool limits.

    Args:
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The configured :class:`httpx.Limits`.
    """
    config = config or settings
    return httpx.Limits(
        max_connections=config.HTTP_MAX_CONNECTIONS,
        max_keepalive_connections=min(
            config.HTTP_MAX_KEEPALIVE_CONNECTIONS, config.HTTP_MAX_CONNECTIONS
        ),
        keepalive_expiry=config.HTTP_KEEPALIVE_EXPIRY_SECONDS,
    )


def build_timeout(
    total_seconds: float | None = None,
    *,
    connect_seconds: float | None = None,
    config: Settings | None = None,
) -> httpx.Timeout:
    """Return a timeout policy for an upstream call.

    The connect timeout is kept short and separate from the read timeout: a
    provider that is slow to answer deserves patience, while one that will not
    accept a connection at all deserves none.

    Args:
        total_seconds: Read/write/pool budget. Defaults to ``HTTP_TIMEOUT``.
        connect_seconds: Connect budget. Defaults to the connect timeout or the
            total, whichever is smaller.
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The configured :class:`httpx.Timeout`.
    """
    config = config or settings
    total = total_seconds if total_seconds is not None else config.HTTP_TIMEOUT_SECONDS
    connect = connect_seconds if connect_seconds is not None else min(total, 10.0)
    return httpx.Timeout(total, connect=connect, pool=_POOL_TIMEOUT_SECONDS)


def build_transport(config: Settings | None = None) -> httpx.AsyncHTTPTransport:
    """Return the shared transport.

    ``retries`` covers connection establishment only: httpx never replays a
    request that reached the server, so a retried call cannot duplicate a
    side effect upstream.

    Args:
        config: Settings instance. Defaults to the global singleton.

    Returns:
        The configured transport.
    """
    config = config or settings
    return httpx.AsyncHTTPTransport(
        retries=config.HTTP_CONNECT_RETRIES,
        limits=build_limits(config),
        http2=False,
    )


def build_client(
    *,
    base_url: str = "",
    timeout_seconds: float | None = None,
    headers: dict[str, str] | None = None,
    config: Settings | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Build a pooled asynchronous HTTP client.

    Args:
        base_url: Base URL prefixed to every relative request.
        timeout_seconds: Read budget for this upstream. Defaults to the
            platform-wide ``HTTP_TIMEOUT``.
        headers: Default headers sent with every request.
        config: Settings instance. Defaults to the global singleton.
        **kwargs: Extra keyword arguments forwarded to :class:`httpx.AsyncClient`.

    Returns:
        A client whose pool, timeout and retry policy match the deployment.
    """
    config = config or settings
    client = httpx.AsyncClient(
        base_url=base_url,
        timeout=build_timeout(timeout_seconds, config=config),
        limits=build_limits(config),
        transport=build_transport(config),
        headers=headers or {},
        follow_redirects=True,
        **kwargs,
    )
    log.debug(
        "HTTP client built (base_url={}, timeout={}s, max_connections={})",
        base_url or "-",
        timeout_seconds if timeout_seconds is not None else config.HTTP_TIMEOUT_SECONDS,
        config.HTTP_MAX_CONNECTIONS,
    )
    return client


def describe_http_policy(config: Settings | None = None) -> dict[str, Any]:
    """Return the outbound HTTP policy, for the operations endpoints."""
    config = config or settings
    return {
        "timeout_seconds": config.HTTP_TIMEOUT_SECONDS,
        "max_connections": config.HTTP_MAX_CONNECTIONS,
        "max_keepalive_connections": config.HTTP_MAX_KEEPALIVE_CONNECTIONS,
        "keepalive_expiry_seconds": config.HTTP_KEEPALIVE_EXPIRY_SECONDS,
        "connect_retries": config.HTTP_CONNECT_RETRIES,
    }


__all__ = [
    "build_client",
    "build_limits",
    "build_timeout",
    "build_transport",
    "describe_http_policy",
]
