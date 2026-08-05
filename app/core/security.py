"""Transport- and process-level security primitives.

This module holds infrastructure security concerns only — secure token
generation, constant-time comparisons, secret redaction and response header
policy. Authentication and authorisation flows are deliberately out of scope
for this milestone.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Final

from app.core.config import Settings, settings
from app.core.constants import HSTS_HEADER, SECURITY_HEADERS, SENSITIVE_HEADERS

#: Number of leading/trailing characters kept when masking a secret.
_MASK_VISIBLE_CHARS: Final[int] = 4
_MASK_PLACEHOLDER: Final[str] = "***"


def generate_token(num_bytes: int = 32) -> str:
    """Return a cryptographically secure URL-safe token.

    Args:
        num_bytes: Amount of entropy in bytes.

    Returns:
        A URL-safe base64 encoded random string.
    """
    return secrets.token_urlsafe(num_bytes)


def generate_hex_token(num_bytes: int = 16) -> str:
    """Return a cryptographically secure hexadecimal token.

    Args:
        num_bytes: Amount of entropy in bytes.

    Returns:
        A lower-case hexadecimal random string.
    """
    return secrets.token_hex(num_bytes)


def constant_time_compare(left: str, right: str) -> bool:
    """Compare two strings without leaking timing information.

    Args:
        left: First value.
        right: Second value.

    Returns:
        ``True`` when both values are identical.
    """
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def sign_payload(payload: str, *, secret: str | None = None) -> str:
    """Return a hex HMAC-SHA256 signature for ``payload``.

    Useful for signing webhooks, cache keys and opaque cursors.

    Args:
        payload: Value to sign.
        secret: Signing key. Defaults to the application secret key.

    Returns:
        The hexadecimal signature.
    """
    key = (secret or settings.SECRET_KEY).encode("utf-8")
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_signature(payload: str, signature: str, *, secret: str | None = None) -> bool:
    """Verify an HMAC-SHA256 signature produced by :func:`sign_payload`.

    Args:
        payload: The originally signed value.
        signature: The signature to verify.
        secret: Signing key. Defaults to the application secret key.

    Returns:
        ``True`` when the signature matches.
    """
    return constant_time_compare(sign_payload(payload, secret=secret), signature)


def hash_value(value: str) -> str:
    """Return the SHA-256 hex digest of ``value``.

    Intended for non-reversible identifiers such as cache keys, never for
    password storage.

    Args:
        value: Value to digest.

    Returns:
        The hexadecimal digest.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def mask_secret(value: str | None, visible: int = _MASK_VISIBLE_CHARS) -> str:
    """Mask a secret so it can be safely logged.

    Args:
        value: Secret value, may be ``None``.
        visible: Number of characters preserved at each end.

    Returns:
        A masked representation of the secret.
    """
    if not value:
        return _MASK_PLACEHOLDER
    if len(value) <= visible * 2:
        return _MASK_PLACEHOLDER
    return f"{value[:visible]}{_MASK_PLACEHOLDER}{value[-visible:]}"


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Return a copy of ``headers`` with sensitive values redacted.

    Args:
        headers: Raw request or response headers.

    Returns:
        Headers safe to write to the logs.
    """
    return {
        key: (_MASK_PLACEHOLDER if key.lower() in SENSITIVE_HEADERS else value)
        for key, value in headers.items()
    }


def build_security_headers(config: Settings | None = None) -> dict[str, str]:
    """Return the security headers applied to every response.

    HSTS is only advertised in production, where TLS termination is guaranteed.

    Args:
        config: Settings instance. Defaults to the global singleton.

    Returns:
        Mapping of header names to values.
    """
    config = config or settings
    headers = dict(SECURITY_HEADERS)
    if config.is_production:
        headers[HSTS_HEADER[0]] = HSTS_HEADER[1]
    return headers


__all__ = [
    "build_security_headers",
    "constant_time_compare",
    "generate_hex_token",
    "generate_token",
    "hash_value",
    "mask_secret",
    "redact_headers",
    "sign_payload",
    "verify_signature",
]
