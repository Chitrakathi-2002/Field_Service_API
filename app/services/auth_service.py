from uuid import UUID

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException, UnauthorizedException
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth import TokenResponse
from app.schemas.user import UserSummary
from app.services.audit_service import AuditService


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.audit = AuditService(session)

    async def login(
        self,
        *,
        email: str,
        password: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> TokenResponse:
        user = await self.user_repo.get_by_email(email)
        if user is None or not verify_password(password, user.password_hash):
            raise UnauthorizedException("Invalid email or password", code="INVALID_CREDENTIALS")

        if not user.is_active:
            raise ForbiddenException(
                "Account is deactivated. Contact your administrator.", code="ACCOUNT_INACTIVE"
            )

        await self.user_repo.update_last_login(user)
        await self.audit.record(
            action="USER_LOGIN",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            actor_role=user.role.value,
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()

        return TokenResponse(
            access_token=create_access_token(str(user.id), user.role.value),
            refresh_token=create_refresh_token(str(user.id)),
            user=UserSummary.model_validate(user),
        )

    async def refresh(self, *, refresh_token: str) -> TokenResponse:
        try:
            payload = decode_token(refresh_token)
        except jwt.PyJWTError as exc:
            raise UnauthorizedException(
                "Invalid or expired refresh token", code="INVALID_TOKEN"
            ) from exc

        if payload.get("type") != "refresh" or not payload.get("sub"):
            raise UnauthorizedException("Invalid refresh token type", code="INVALID_TOKEN")

        try:
            user_id = UUID(str(payload["sub"]))
        except ValueError as exc:
            raise UnauthorizedException("Invalid token subject", code="INVALID_TOKEN") from exc

        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise UnauthorizedException("User not found", code="USER_NOT_FOUND")
        if not user.is_active:
            raise ForbiddenException("Account is deactivated", code="ACCOUNT_INACTIVE")

        return TokenResponse(
            access_token=create_access_token(str(user.id), user.role.value),
            refresh_token=create_refresh_token(str(user.id)),
            user=UserSummary.model_validate(user),
        )

    async def change_password(
        self,
        *,
        user: User,
        current_password: str,
        new_password: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> None:
        if not verify_password(current_password, user.password_hash):
            raise UnauthorizedException("Current password is incorrect", code="INVALID_PASSWORD")

        await self.user_repo.update_password_hash(user, hash_password(new_password))
        await self.audit.record(
            action="PASSWORD_CHANGED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            actor_role=user.role.value,
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
