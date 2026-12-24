import logging
from typing import TypeVar

from fastapi import Request, status
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

T = TypeVar("T")


class AppException(Exception):
    """Base application exception with structured error code."""

    def __init__(
        self,
        message: str,
        code: str = "APP_ERROR",
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: dict | None = None,
    ) -> None:
        self.message = message
        self.code = code
        self.status_code = status_code
        # Optional machine-readable context for the client (e.g. the existing duplicate record).
        self.details = details
        super().__init__(message)


class UnauthorizedException(AppException):
    def __init__(
        self, message: str = "Authentication required", code: str = "UNAUTHORIZED"
    ) -> None:
        super().__init__(message=message, code=code, status_code=status.HTTP_401_UNAUTHORIZED)


class ForbiddenException(AppException):
    def __init__(
        self,
        message: str = "You do not have permission to perform this action",
        code: str = "FORBIDDEN",
    ) -> None:
        super().__init__(message=message, code=code, status_code=status.HTTP_403_FORBIDDEN)


class NotFoundException(AppException):
    def __init__(self, message: str = "Resource not found", code: str = "NOT_FOUND") -> None:
        super().__init__(message=message, code=code, status_code=status.HTTP_404_NOT_FOUND)


def require_found(record: T | None, message: str, code: str) -> T:
    """The record, or a 404 with this message and code when there is none."""
    if record is None:
        raise NotFoundException(message, code=code)
    return record


class TooManyAttemptsException(AppException):
    def __init__(self, message: str, code: str = "ACCOUNT_LOCKED") -> None:
        super().__init__(message=message, code=code, status_code=status.HTTP_423_LOCKED)


class ConflictException(AppException):
    def __init__(
        self,
        message: str = "Resource conflict",
        code: str = "CONFLICT",
        details: dict | None = None,
    ) -> None:
        super().__init__(
            message=message, code=code, status_code=status.HTTP_409_CONFLICT, details=details
        )


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    headers: dict | None = None,
    details: dict | None = None,
) -> JSONResponse:
    error: dict = {
        "code": code,
        "message": message,
        "request_id": getattr(request.state, "request_id", None),
    }
    if details:
        error["details"] = details
    return JSONResponse(status_code=status_code, content={"error": error}, headers=headers)


_SECURITY_STATUSES = {401, 403, 423, 429}


async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    retry_after = getattr(exc, "retry_after", None)
    if exc.status_code in _SECURITY_STATUSES:
        # Authentication/authorization failures: the code says why (IDOR_DENIED, TOKEN_REUSED,
        # RATE_LIMITED ...). Never the submitted credentials.
        logger.warning(
            "Request denied: %s",
            exc.code,
            extra={"event": "security.denied", "code": exc.code, "status": exc.status_code},
        )
    elif exc.status_code >= 500:
        logger.error("Application error: %s", exc.code, extra={"code": exc.code})
    return _error_response(
        request,
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        headers={"Retry-After": str(retry_after)} if retry_after else None,
        details=exc.details,
    )


async def integrity_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """A constraint violation that slipped past service-level checks (e.g. a race)."""
    logger.warning(
        "Integrity error",
        extra={"event": "db.integrity_error", "error_type": type(exc).__name__},
    )
    return _error_response(
        request,
        status_code=status.HTTP_409_CONFLICT,
        code="CONSTRAINT_VIOLATION",
        message="The request conflicts with existing data. Refresh and try again.",
    )


async def database_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """The database is unreachable or failed mid-request (connection lost, timeout)."""
    logger.error("Database error", exc_info=exc, extra={"event": "db.error"})
    return _error_response(
        request,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        code="SERVICE_UNAVAILABLE",
        message="The service is temporarily unavailable. Please try again shortly.",
        headers={"Retry-After": "5"},
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last resort: log the full error server-side, return a generic message with the request id
    so support can find the log line. Internal details never reach the client."""
    # Runs outside RequestContextMiddleware (Starlette's ServerErrorMiddleware), so take the
    # request id from the request rather than the logging context.
    logger.error(
        "Unhandled exception",
        exc_info=exc,
        extra={
            "event": "app.unhandled",
            "request_id": getattr(request.state, "request_id", None),
            "http_method": request.method,
            "route": getattr(request.scope.get("route"), "path", None),
        },
    )
    return _error_response(
        request,
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="INTERNAL_ERROR",
        message="Something went wrong. Quote the request id if you contact support.",
    )
