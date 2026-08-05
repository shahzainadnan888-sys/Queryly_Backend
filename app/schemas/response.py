"""Standard API response envelope.

Every endpoint answers with the same shape::

    {"success": true, "message": "...", "data": {}, "meta": {}}
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.constants import DEFAULT_ERROR_MESSAGE, DEFAULT_SUCCESS_MESSAGE


class ErrorDetail(BaseModel):
    """A single field-level validation problem."""

    model_config = ConfigDict(extra="allow")

    field: str = Field(description="Dotted path of the offending field.")
    message: str = Field(description="Why the value was rejected.")
    type: str = Field(description="Machine-readable validation error type.")


class ErrorInfo(BaseModel):
    """Machine-readable error description carried inside ``meta``."""

    model_config = ConfigDict(extra="allow")

    code: str = Field(description="Stable, machine-readable error code.")
    message: str = Field(description="Human-readable error message.")
    details: Any = Field(default=None, description="Optional structured error context.")


class APIResponse[DataT](BaseModel):
    """Generic success envelope returned by every endpoint."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": True,
                "message": "Request completed successfully.",
                "data": {},
                "meta": {},
            }
        }
    )

    success: bool = Field(default=True, description="Whether the request succeeded.")
    message: str = Field(
        default=DEFAULT_SUCCESS_MESSAGE, description="Human-readable outcome message."
    )
    data: DataT | None = Field(default=None, description="Response payload.")
    meta: dict[str, Any] = Field(
        default_factory=dict, description="Pagination, timing and diagnostic metadata."
    )


class ErrorResponse(BaseModel):
    """Envelope returned for every failed request."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "success": False,
                "message": "The requested resource was not found.",
                "data": None,
                "meta": {
                    "request_id": "0f7b1d2a-6f0c-4a1e-9f6f-2f5a3c0b7a11",
                    "error": {
                        "code": "not_found",
                        "message": "The requested resource was not found.",
                    },
                },
            }
        }
    )

    success: bool = Field(default=False, description="Always ``false`` for errors.")
    message: str = Field(default=DEFAULT_ERROR_MESSAGE, description="Human-readable error message.")
    data: None = Field(default=None, description="Always ``null`` for errors.")
    meta: dict[str, Any] = Field(
        default_factory=dict, description="Diagnostics including ``request_id`` and ``error``."
    )


#: Shape FastAPI expects for a route's extra ``responses`` documentation. The
#: alias exists so every route module can declare its error responses as a
#: typed constant rather than an untyped dict literal.
type ResponseSpec = dict[int | str, dict[str, Any]]


def error_responses(*status_codes: int) -> ResponseSpec:
    """Return OpenAPI ``responses`` entries for the given error statuses.

    Every error in this API shares one envelope, so documenting a status is
    always the same three lines. Declaring them here keeps route modules from
    repeating the literal — and keeps the documented shape in step with the
    handler that actually produces it.

    Args:
        *status_codes: HTTP statuses this route can answer with.

    Returns:
        A mapping suitable for a route's ``responses`` argument.
    """
    return {code: {"model": ErrorResponse} for code in status_codes}


__all__ = [
    "APIResponse",
    "ErrorDetail",
    "ErrorInfo",
    "ErrorResponse",
    "ResponseSpec",
    "error_responses",
]
