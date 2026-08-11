"""Custom exception hierarchy and global exception handlers.

Every failure that leaves the application is converted into the standard API
envelope so that clients only ever have to parse one response shape.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.constants import DEFAULT_ERROR_MESSAGE, WWW_AUTHENTICATE_BEARER, ErrorCode
from app.core.logging import get_logger, get_request_id

log = get_logger(__name__)


# ----------------------------------------------------------------------
# Exception hierarchy
# ----------------------------------------------------------------------
class QuerylyError(Exception):
    """Base class for every error raised deliberately by the application."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    error_code: ErrorCode = ErrorCode.INTERNAL_ERROR
    message: str = DEFAULT_ERROR_MESSAGE

    def __init__(
        self,
        message: str | None = None,
        *,
        error_code: ErrorCode | None = None,
        status_code: int | None = None,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Initialise the error.

        Args:
            message: Human-readable description returned to the client.
            error_code: Machine-readable code overriding the class default.
            status_code: HTTP status overriding the class default.
            details: Optional structured payload with extra context.
            headers: Optional headers to attach to the error response.
        """
        self.message = message or self.message
        self.error_code = error_code or self.error_code
        self.status_code = status_code or self.status_code
        self.details = details
        self.headers = headers
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        """Return the error payload used inside the response envelope."""
        payload: dict[str, Any] = {"code": self.error_code.value, "message": self.message}
        if self.details is not None:
            payload["details"] = self.details
        return payload


class BadRequestError(QuerylyError):
    """The request was malformed or semantically invalid."""

    status_code = status.HTTP_400_BAD_REQUEST
    error_code = ErrorCode.BAD_REQUEST
    message = "The request could not be processed."


class ValidationFailedError(QuerylyError):
    """Input failed validation."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    error_code = ErrorCode.VALIDATION_ERROR
    message = "Request validation failed."


class UnauthorizedError(QuerylyError):
    """Credentials are missing or invalid."""

    status_code = status.HTTP_401_UNAUTHORIZED
    error_code = ErrorCode.UNAUTHORIZED
    message = "Authentication is required."


class ForbiddenError(QuerylyError):
    """The caller is authenticated but not allowed to perform the action."""

    status_code = status.HTTP_403_FORBIDDEN
    error_code = ErrorCode.FORBIDDEN
    message = "You do not have permission to perform this action."


class NotFoundError(QuerylyError):
    """The requested resource does not exist."""

    status_code = status.HTTP_404_NOT_FOUND
    error_code = ErrorCode.NOT_FOUND
    message = "The requested resource was not found."


class ConflictError(QuerylyError):
    """The request conflicts with the current state of the resource."""

    status_code = status.HTTP_409_CONFLICT
    error_code = ErrorCode.CONFLICT
    message = "The request conflicts with the current resource state."


class RateLimitError(QuerylyError):
    """The caller exceeded the allowed request rate."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    error_code = ErrorCode.RATE_LIMITED
    message = "Too many requests. Please retry later."


class DatabaseError(QuerylyError):
    """A database operation failed."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_code = ErrorCode.DATABASE_ERROR
    message = "A database error occurred."


class CacheError(QuerylyError):
    """A cache (Redis) operation failed."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_code = ErrorCode.CACHE_ERROR
    message = "A cache error occurred."


class ExternalServiceError(QuerylyError):
    """An upstream third-party service failed or timed out."""

    status_code = status.HTTP_502_BAD_GATEWAY
    error_code = ErrorCode.EXTERNAL_SERVICE_ERROR
    message = "An upstream service is currently unavailable."


class ServiceUnavailableError(QuerylyError):
    """The service, or one of its dependencies, is temporarily unavailable."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_code = ErrorCode.SERVICE_UNAVAILABLE
    message = "The service is temporarily unavailable."


# ----------------------------------------------------------------------
# Authentication and authorisation
#
# The credential errors deliberately share one opaque message: telling a caller
# whether an address is registered, or whether the password alone was wrong,
# turns the sign-in endpoint into an account-enumeration oracle.
# ----------------------------------------------------------------------
class AuthenticationError(UnauthorizedError):
    """Base class for every failure to establish who the caller is."""

    def __init__(self, message: str | None = None, **kwargs: Any) -> None:
        """Attach the ``WWW-Authenticate`` challenge expected on a 401."""
        headers = kwargs.pop("headers", None) or {"WWW-Authenticate": WWW_AUTHENTICATE_BEARER}
        super().__init__(message, headers=headers, **kwargs)


class InvalidCredentialsError(AuthenticationError):
    """The supplied email/password pair did not match an active account."""

    error_code = ErrorCode.INVALID_CREDENTIALS
    message = "Incorrect email or password."


class InvalidTokenError(AuthenticationError):
    """The token is malformed, mis-signed, revoked or of the wrong type."""

    error_code = ErrorCode.INVALID_TOKEN
    message = "The token is invalid."


class ExpiredTokenError(AuthenticationError):
    """The token is well-formed but past its expiry."""

    error_code = ErrorCode.EXPIRED_TOKEN
    message = "The token has expired."


class RevokedTokenError(AuthenticationError):
    """The token was explicitly revoked, for example by signing out."""

    error_code = ErrorCode.REVOKED_TOKEN
    message = "The token has been revoked."


class InactiveUserError(ForbiddenError):
    """The account exists but has been deactivated."""

    error_code = ErrorCode.INACTIVE_USER
    message = "This account is inactive."


class UserAlreadyExistsError(ConflictError):
    """The email address or username is already taken."""

    error_code = ErrorCode.USER_ALREADY_EXISTS
    message = "An account with these details already exists."


class UserNotFoundError(NotFoundError):
    """The requested account does not exist."""

    error_code = ErrorCode.USER_NOT_FOUND
    message = "The requested user was not found."


class WeakPasswordError(ValidationFailedError):
    """The password does not meet the strength policy."""

    error_code = ErrorCode.WEAK_PASSWORD
    message = "The password does not meet the security requirements."


# ----------------------------------------------------------------------
# Uploads
# ----------------------------------------------------------------------
class InvalidImageError(ValidationFailedError):
    """The uploaded file is not an image in an accepted format."""

    error_code = ErrorCode.INVALID_IMAGE
    message = "The uploaded file is not a supported image."


class FileTooLargeError(QuerylyError):
    """The uploaded file exceeds the size limit."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    error_code = ErrorCode.FILE_TOO_LARGE
    message = "The uploaded file is too large."


# ----------------------------------------------------------------------
# AI chat
# ----------------------------------------------------------------------
class ConversationNotFoundError(NotFoundError):
    """The conversation does not exist, or belongs to another account."""

    error_code = ErrorCode.CONVERSATION_NOT_FOUND
    message = "The requested conversation was not found."


class AIProviderError(ExternalServiceError):
    """The AI provider rejected the request or failed to answer it."""

    error_code = ErrorCode.AI_PROVIDER_ERROR
    message = "The AI service could not complete this request."


class AITimeoutError(QuerylyError):
    """The AI provider did not answer within the configured timeout."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    error_code = ErrorCode.AI_TIMEOUT
    message = "The AI service took too long to respond. Please try again."


class AIRateLimitError(RateLimitError):
    """The AI provider's rate limit was exceeded."""

    error_code = ErrorCode.AI_RATE_LIMITED
    message = "The AI service is busy. Please retry in a moment."


class AIUnavailableError(ServiceUnavailableError):
    """No AI provider is configured for this deployment."""

    error_code = ErrorCode.AI_UNAVAILABLE
    message = "The AI service is not configured."


# ----------------------------------------------------------------------
# Web search
# ----------------------------------------------------------------------
class SearchProviderError(ExternalServiceError):
    """The search provider rejected the request or failed to answer it."""

    error_code = ErrorCode.SEARCH_PROVIDER_ERROR
    message = "The search service could not complete this request."


class SearchTimeoutError(QuerylyError):
    """The search provider did not answer within the configured timeout."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    error_code = ErrorCode.SEARCH_TIMEOUT
    message = "The search service took too long to respond. Please try again."


class SearchRateLimitError(RateLimitError):
    """The search provider's rate limit was exceeded."""

    error_code = ErrorCode.SEARCH_RATE_LIMITED
    message = "The search service is busy. Please retry in a moment."


class SearchUnavailableError(ServiceUnavailableError):
    """No search provider is configured for this deployment."""

    error_code = ErrorCode.SEARCH_UNAVAILABLE
    message = "The search service is not configured."


class NoSearchResultsError(NotFoundError):
    """The provider answered, but found nothing usable."""

    error_code = ErrorCode.NO_SEARCH_RESULTS
    message = "No results were found for this query."


# ----------------------------------------------------------------------
# Maps and places
# ----------------------------------------------------------------------
class MapsUnavailableError(ServiceUnavailableError):
    """No map provider is configured for this deployment."""

    error_code = ErrorCode.MAPS_UNAVAILABLE
    message = "The maps service is not configured."


class GeocodingError(ExternalServiceError):
    """The geocoder rejected the request or failed to answer it."""

    error_code = ErrorCode.GEOCODING_ERROR
    message = "The geocoding service could not complete this request."


class GeocodingTimeoutError(QuerylyError):
    """The geocoder did not answer within the configured timeout."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    error_code = ErrorCode.GEOCODING_TIMEOUT
    message = "The geocoding service took too long to respond."


class GeocodingRateLimitError(RateLimitError):
    """The geocoder's usage policy limit was exceeded."""

    error_code = ErrorCode.GEOCODING_RATE_LIMITED
    message = "The geocoding service is rate limited. Please retry shortly."


class PlacesError(ExternalServiceError):
    """The place provider rejected the request or failed to answer it."""

    error_code = ErrorCode.PLACES_ERROR
    message = "The places service could not complete this request."


class PlacesTimeoutError(QuerylyError):
    """The place provider did not answer within the configured timeout."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    error_code = ErrorCode.PLACES_TIMEOUT
    message = "The places service took too long to respond."


class LocationNotFoundError(NotFoundError):
    """The address or coordinate could not be resolved."""

    error_code = ErrorCode.LOCATION_NOT_FOUND
    message = "That location could not be found."


class NoPlacesFoundError(NotFoundError):
    """The search ran, but nothing matched nearby."""

    error_code = ErrorCode.NO_PLACES_FOUND
    message = "No matching places were found nearby."


class LocationRequiredError(QuerylyError):
    """The request needs a location that the caller has not supplied."""

    status_code = status.HTTP_400_BAD_REQUEST
    error_code = ErrorCode.LOCATION_REQUIRED
    message = "A location is required to answer this."


# ----------------------------------------------------------------------
# Traffic management
# ----------------------------------------------------------------------
class TooManyRequestsError(RateLimitError):
    """The caller exceeded the allowance for this endpoint.

    Carries ``Retry-After`` and the ``X-RateLimit-*`` headers, so a client is
    told exactly how long to wait rather than having to guess.
    """

    error_code = ErrorCode.TOO_MANY_REQUESTS
    message = "Too many requests. Please slow down and retry shortly."


class DuplicateRequestError(ConflictError):
    """An identical request from the same caller is still being processed.

    Rejecting the second attempt is deliberate: replaying an expensive upstream
    call because a client double-submitted costs money and, for a conversation,
    would write the same exchange twice.
    """

    error_code = ErrorCode.DUPLICATE_REQUEST
    message = "An identical request is already being processed."


class MaintenanceError(QuerylyError):
    """A background maintenance job could not complete."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    error_code = ErrorCode.MAINTENANCE_FAILED
    message = "The maintenance task could not be completed."


# ----------------------------------------------------------------------
# Real estate and customer support
#
# Every "not found" here is raised for a record that exists but belongs to
# somebody else, as well as for one that does not exist at all. Answering 404
# in both cases is deliberate: a 403 would confirm the identifier is real, and
# an enumeration of other customers' tickets is not something to hand out.
# ----------------------------------------------------------------------
class PropertyNotFoundError(NotFoundError):
    """The property does not exist."""

    error_code = ErrorCode.PROPERTY_NOT_FOUND
    message = "The requested property was not found."


class PropertyUnavailableError(ConflictError):
    """The property is no longer on the market."""

    error_code = ErrorCode.PROPERTY_UNAVAILABLE
    message = "This property is no longer available."


class PropertyImageNotFoundError(NotFoundError):
    """The photograph does not exist, or belongs to another property.

    An image identifier that is real but filed under a different listing is
    answered the same way as one that does not exist: the alternative confirms
    which identifiers are live, and a photograph is addressed *through* its
    property precisely so that one listing cannot reach into another's media.
    """

    error_code = ErrorCode.PROPERTY_IMAGE_NOT_FOUND
    message = "The requested property image was not found."


class PropertyImageLimitError(ConflictError):
    """The listing already holds as many photographs as it may."""

    error_code = ErrorCode.PROPERTY_IMAGE_LIMIT_REACHED
    message = "This property already holds the maximum number of images."


class VisitNotFoundError(NotFoundError):
    """The viewing does not exist, or belongs to another account."""

    error_code = ErrorCode.VISIT_NOT_FOUND
    message = "The requested visit was not found."


class VisitAlreadyBookedError(ConflictError):
    """The account already holds an open viewing for this property."""

    error_code = ErrorCode.VISIT_ALREADY_BOOKED
    message = "You already have a visit booked for this property."


class InvalidVisitSlotError(ValidationFailedError):
    """The requested slot falls outside the bookable window."""

    error_code = ErrorCode.INVALID_VISIT_SLOT
    message = "The requested visit time is not available."


class TicketNotFoundError(NotFoundError):
    """The ticket does not exist, or belongs to another account."""

    error_code = ErrorCode.TICKET_NOT_FOUND
    message = "The requested support ticket was not found."


class TicketClosedError(ConflictError):
    """The ticket has been resolved and no longer accepts changes."""

    error_code = ErrorCode.TICKET_CLOSED
    message = "This support ticket is already closed."


class ComplaintNotFoundError(NotFoundError):
    """The complaint does not exist, or belongs to another account."""

    error_code = ErrorCode.COMPLAINT_NOT_FOUND
    message = "The requested complaint was not found."


class RefundNotFoundError(NotFoundError):
    """The refund request does not exist, or belongs to another account."""

    error_code = ErrorCode.REFUND_NOT_FOUND
    message = "The requested refund was not found."


# ----------------------------------------------------------------------
# Platform features
# ----------------------------------------------------------------------
class NotificationNotFoundError(NotFoundError):
    """The notification does not exist, or belongs to another account."""

    error_code = ErrorCode.NOTIFICATION_NOT_FOUND
    message = "The requested notification was not found."


class ImageNotFoundError(NotFoundError):
    """The generated image does not exist, or belongs to another account."""

    error_code = ErrorCode.IMAGE_NOT_FOUND
    message = "The requested image was not found."


class ImageGenerationError(ExternalServiceError):
    """The image provider rejected the request or failed to answer it."""

    error_code = ErrorCode.IMAGE_GENERATION_FAILED
    message = "The image could not be generated."


class UnsupportedFileTypeError(ValidationFailedError):
    """The uploaded file is not a format this endpoint accepts."""

    error_code = ErrorCode.UNSUPPORTED_FILE_TYPE
    message = "This file type is not supported."


class UploadNotFoundError(NotFoundError):
    """The stored file does not exist, or belongs to another account."""

    error_code = ErrorCode.UPLOAD_NOT_FOUND
    message = "The requested file was not found."


# ----------------------------------------------------------------------
# Envelope helpers
# ----------------------------------------------------------------------
def error_response(exc: QuerylyError) -> JSONResponse:
    """Render an application error as the standard envelope.

    Middleware needs this: an exception raised inside a middleware never
    reaches the exception handlers — Starlette installs those *below* the
    middleware stack — so a layer like the rate limiter has to build the
    response itself rather than raise.

    Args:
        exc: The error to render.

    Returns:
        The JSON response, including any headers the error carries.
    """
    return _error_response(
        status_code=exc.status_code,
        message=exc.message,
        error=exc.to_dict(),
        headers=exc.headers,
    )


def _error_response(
    *,
    status_code: int,
    message: str,
    error: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a :class:`JSONResponse` carrying the standard error envelope."""
    body: dict[str, Any] = {
        "success": False,
        "message": message,
        "data": None,
        "meta": {"request_id": get_request_id(), "error": error},
    }
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def _format_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    """Normalise pydantic validation errors into a JSON-safe structure."""
    formatted: list[dict[str, Any]] = []
    for error in errors:
        location = [str(part) for part in error.get("loc", ())]
        formatted.append(
            {
                "field": ".".join(location) or "body",
                "message": error.get("msg", "Invalid value."),
                "type": error.get("type", "value_error"),
            }
        )
    return formatted


# ----------------------------------------------------------------------
# Handlers
# ----------------------------------------------------------------------
async def queryly_exception_handler(request: Request, exc: QuerylyError) -> JSONResponse:
    """Render a deliberate application error."""
    log.warning(
        "Application error [{}] {} {} -> {}: {}",
        exc.error_code.value,
        request.method,
        request.url.path,
        exc.status_code,
        exc.message,
    )
    return _error_response(
        status_code=exc.status_code,
        message=exc.message,
        error=exc.to_dict(),
        headers=exc.headers,
    )


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Render a Starlette/FastAPI ``HTTPException`` in the standard envelope."""
    message = exc.detail if isinstance(exc.detail, str) else DEFAULT_ERROR_MESSAGE
    error: dict[str, Any] = {
        "code": _http_status_to_code(exc.status_code).value,
        "message": message,
    }
    if not isinstance(exc.detail, str):
        error["details"] = exc.detail

    log.warning(
        "HTTP error {} {} -> {}: {}", request.method, request.url.path, exc.status_code, message
    )
    return _error_response(
        status_code=exc.status_code,
        message=message,
        error=error,
        headers=getattr(exc, "headers", None),
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Render request validation failures with per-field details."""
    details = _format_validation_errors(exc.errors())
    log.warning(
        "Validation error {} {}: {} issue(s)", request.method, request.url.path, len(details)
    )
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        message="Request validation failed.",
        error={
            "code": ErrorCode.VALIDATION_ERROR.value,
            "message": "Request validation failed.",
            "details": details,
        },
    )


async def pydantic_validation_exception_handler(
    request: Request, exc: ValidationError
) -> JSONResponse:
    """Render internal pydantic validation failures without leaking internals."""
    log.error(
        "Response/model validation error {} {}: {}",
        request.method,
        request.url.path,
        exc.errors(),
    )
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        message="The server produced an invalid response.",
        error={
            "code": ErrorCode.INTERNAL_ERROR.value,
            "message": "The server produced an invalid response.",
        },
    )


async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    """Render database failures without exposing driver internals."""
    log.opt(exception=exc).error(
        "Database error {} {}: {}", request.method, request.url.path, type(exc).__name__
    )
    return _error_response(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        message=DatabaseError.message,
        error={"code": ErrorCode.DATABASE_ERROR.value, "message": DatabaseError.message},
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last-resort handler: log the traceback, return an opaque 500."""
    log.opt(exception=exc).error(
        "Unhandled exception {} {}: {}", request.method, request.url.path, type(exc).__name__
    )
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        message=DEFAULT_ERROR_MESSAGE,
        error={"code": ErrorCode.INTERNAL_ERROR.value, "message": DEFAULT_ERROR_MESSAGE},
    )


def _http_status_to_code(status_code: int) -> ErrorCode:
    """Map an HTTP status code onto the closest :class:`ErrorCode`."""
    mapping: dict[int, ErrorCode] = {
        status.HTTP_400_BAD_REQUEST: ErrorCode.BAD_REQUEST,
        status.HTTP_401_UNAUTHORIZED: ErrorCode.UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN: ErrorCode.FORBIDDEN,
        status.HTTP_404_NOT_FOUND: ErrorCode.NOT_FOUND,
        status.HTTP_409_CONFLICT: ErrorCode.CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT: ErrorCode.VALIDATION_ERROR,
        status.HTTP_429_TOO_MANY_REQUESTS: ErrorCode.RATE_LIMITED,
        status.HTTP_502_BAD_GATEWAY: ErrorCode.EXTERNAL_SERVICE_ERROR,
        status.HTTP_503_SERVICE_UNAVAILABLE: ErrorCode.SERVICE_UNAVAILABLE,
    }
    if code := mapping.get(status_code):
        return code
    return ErrorCode.BAD_REQUEST if status_code < 500 else ErrorCode.INTERNAL_ERROR


def register_exception_handlers(app: FastAPI) -> None:
    """Attach every exception handler to the application instance."""
    app.add_exception_handler(QuerylyError, queryly_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(ResponseValidationError, pydantic_validation_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(ValidationError, pydantic_validation_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(SQLAlchemyError, sqlalchemy_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)
    log.debug("Exception handlers registered")


__all__ = [
    "AIProviderError",
    "AIRateLimitError",
    "AITimeoutError",
    "AIUnavailableError",
    "AuthenticationError",
    "BadRequestError",
    "CacheError",
    "ComplaintNotFoundError",
    "ConflictError",
    "ConversationNotFoundError",
    "DatabaseError",
    "DuplicateRequestError",
    "ExpiredTokenError",
    "ExternalServiceError",
    "FileTooLargeError",
    "ForbiddenError",
    "GeocodingError",
    "GeocodingRateLimitError",
    "GeocodingTimeoutError",
    "ImageGenerationError",
    "ImageNotFoundError",
    "InactiveUserError",
    "InvalidCredentialsError",
    "InvalidImageError",
    "InvalidTokenError",
    "InvalidVisitSlotError",
    "LocationNotFoundError",
    "LocationRequiredError",
    "MaintenanceError",
    "MapsUnavailableError",
    "NoPlacesFoundError",
    "NoSearchResultsError",
    "NotFoundError",
    "NotificationNotFoundError",
    "PlacesError",
    "PlacesTimeoutError",
    "PropertyImageLimitError",
    "PropertyImageNotFoundError",
    "PropertyNotFoundError",
    "PropertyUnavailableError",
    "QuerylyError",
    "RateLimitError",
    "RefundNotFoundError",
    "RevokedTokenError",
    "SearchProviderError",
    "SearchRateLimitError",
    "SearchTimeoutError",
    "SearchUnavailableError",
    "ServiceUnavailableError",
    "TicketClosedError",
    "TicketNotFoundError",
    "TooManyRequestsError",
    "UnauthorizedError",
    "UnsupportedFileTypeError",
    "UploadNotFoundError",
    "UserAlreadyExistsError",
    "UserNotFoundError",
    "ValidationFailedError",
    "VisitAlreadyBookedError",
    "VisitNotFoundError",
    "WeakPasswordError",
    "error_response",
    "register_exception_handlers",
]
