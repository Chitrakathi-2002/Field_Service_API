from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc
from app.core.database import get_db
from app.core.exceptions import ForbiddenException, UnauthorizedException
from app.core.logging import user_id_var
from app.core.scope import DataScope, resolve_scope
from app.core.security import decode_token
from app.models.user import User, UserRole, UserStatus
from app.repositories.user_repository import UserRepository

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class RequestInfo:
    """Where a request came from, as stored with administrator actions in the audit trail."""

    ip_address: str | None
    request_id: str | None


def request_id_of(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


async def request_info(request: Request) -> RequestInfo:
    """An unknown address is None here; sign-in uses ``rate_limit.client_ip`` ("unknown")."""
    return RequestInfo(
        ip_address=request.client.host if request.client else None,
        request_id=request_id_of(request),
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Authenticate Bearer JWT and load the live user record from PostgreSQL."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedException("Missing or invalid authorization header", code="MISSING_TOKEN")

    try:
        payload = decode_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise UnauthorizedException(
            "Invalid or expired access token", code="INVALID_TOKEN"
        ) from exc

    if payload.get("type") != "access" or not payload.get("sub"):
        raise UnauthorizedException("Invalid access token", code="INVALID_TOKEN")

    try:
        user_id = UUID(str(payload["sub"]))
    except ValueError as exc:
        raise UnauthorizedException("Invalid token subject", code="INVALID_TOKEN") from exc

    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise UnauthorizedException("Authenticated user no longer exists", code="USER_NOT_FOUND")
    if not user.is_active:
        raise ForbiddenException("Account is deactivated", code="ACCOUNT_INACTIVE")
    if user.status != UserStatus.ACTIVE:
        raise ForbiddenException("Account is not active", code="ACCOUNT_NOT_ACTIVE")

    # Access tokens issued before the latest password change are no longer valid.
    changed_at = as_utc(user.password_changed_at)
    issued_at = payload.get("iat")
    if changed_at is not None and isinstance(issued_at, int | float):
        if int(issued_at) < int(changed_at.timestamp()):
            raise UnauthorizedException(
                "Session ended after a password change", code="INVALID_TOKEN"
            )

    user_id_var.set(str(user.id))  # appears on this request's log lines (an id, not PII)
    return user


async def get_scope(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DataScope:
    """Row-level visibility for the authenticated user."""
    return await resolve_scope(db, current_user)


def require_roles(*allowed_roles: UserRole) -> Callable[[User], User]:
    """Dependency factory enforcing server-side RBAC on protected endpoints."""

    async def _role_checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise ForbiddenException(
                "You do not have permission to access this resource",
                code="ROLE_FORBIDDEN",
            )
        return current_user

    return _role_checker
