"""Helpers for building the standard API response envelope."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.core.constants import DEFAULT_ERROR_MESSAGE, DEFAULT_SUCCESS_MESSAGE, ErrorCode
from app.core.logging import get_request_id
from app.schemas.pagination import PageMeta
from app.schemas.response import APIResponse


def _base_meta(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the meta section seeded with the current request id."""
    meta: dict[str, Any] = {"request_id": get_request_id()}
    if extra:
        meta |= extra
    return meta


def success_response(
    data: Any = None,
    *,
    message: str = DEFAULT_SUCCESS_MESSAGE,
    meta: dict[str, Any] | None = None,
) -> APIResponse[Any]:
    """Build a success envelope.

    Args:
        data: Payload returned to the client.
        message: Human-readable outcome message.
        meta: Additional metadata merged into the ``meta`` section.

    Returns:
        The populated :class:`~app.schemas.response.APIResponse`.
    """
    return APIResponse[Any](success=True, message=message, data=data, meta=_base_meta(meta))


def paginated_response(
    items: Sequence[Any],
    *,
    page: int,
    page_size: int,
    total_items: int,
    message: str = DEFAULT_SUCCESS_MESSAGE,
    meta: dict[str, Any] | None = None,
) -> APIResponse[Any]:
    """Build a success envelope carrying a page of items.

    Args:
        items: Items belonging to the current page.
        page: Current 1-based page number.
        page_size: Items per page.
        total_items: Total number of matching items.
        message: Human-readable outcome message.
        meta: Additional metadata merged into the ``meta`` section.

    Returns:
        An envelope whose ``meta.pagination`` describes the page.
    """
    pagination = PageMeta.create(page=page, page_size=page_size, total_items=total_items)
    merged: dict[str, Any] = {"pagination": pagination.model_dump()}
    if meta:
        merged |= meta
    return APIResponse[Any](
        success=True, message=message, data=list(items), meta=_base_meta(merged)
    )


def error_response(
    message: str = DEFAULT_ERROR_MESSAGE,
    *,
    code: ErrorCode = ErrorCode.INTERNAL_ERROR,
    details: Any = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the error envelope as a plain JSON-serialisable mapping.

    Args:
        message: Human-readable error message.
        code: Machine-readable error code.
        details: Optional structured error context.
        meta: Additional metadata merged into the ``meta`` section.

    Returns:
        The error envelope.
    """
    error: dict[str, Any] = {"code": code.value, "message": message}
    if details is not None:
        error["details"] = details
    return {
        "success": False,
        "message": message,
        "data": None,
        "meta": _base_meta({"error": error, **(meta or {})}),
    }


def json_response(
    data: Any = None,
    *,
    message: str = DEFAULT_SUCCESS_MESSAGE,
    status_code: int = status.HTTP_200_OK,
    meta: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a :class:`JSONResponse` wrapping the standard success envelope.

    Use this when an explicit status code or custom headers are required;
    otherwise return :func:`success_response` directly from the route.

    Args:
        data: Payload returned to the client.
        message: Human-readable outcome message.
        status_code: HTTP status code of the response.
        meta: Additional metadata merged into the ``meta`` section.
        headers: Optional response headers.

    Returns:
        A ready-to-return :class:`JSONResponse`.
    """
    envelope = success_response(data, message=message, meta=meta)
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(envelope),
        headers=headers,
    )


__all__ = ["error_response", "json_response", "paginated_response", "success_response"]
