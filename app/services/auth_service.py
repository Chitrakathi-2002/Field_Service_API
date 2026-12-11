from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    AppException,
    ConflictException,
    ForbiddenException,
    UnauthorizedException,
)
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.user import AccountStatus, RoleName, User, UserSession
from app.repositories.assignment_repository import AssignmentRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import CurrentUserContext, RegisterRequest, TokenResponse
from app.schemas.user import SupervisorBrief, UserProfileUpdate, UserSummary
from app.services.audit_service import AuditService


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.assignment_repo = AssignmentRepository(session)
        self.audit = AuditService(session)

    async def register(
        self,
        *,
        payload: RegisterRequest,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> UserSummary:
        if payload.role == RoleName.SALES_ADMINISTRATOR:
            raise ForbiddenException(
                "Sales Administrator cannot be registered publicly",
                code="ROLE_NOT_ALLOWED",
            )

        if await self.user_repo.get_by_email(payload.email) is not None:
            raise ConflictException("Email address is already registered", code="EMAIL_EXISTS")

        if await self.user_repo.get_by_mobile(payload.mobile_number) is not None:
            raise ConflictException("Mobile number is already registered", code="MOBILE_EXISTS")

        roles = await self.user_repo.ensure_default_roles()
        role_obj = roles.get(payload.role)
        if role_obj is None:
            raise AppException("Selected role is not configured", code="ROLE_NOT_FOUND")

        user = User(
            full_name=payload.full_name.strip(),
            email=payload.email.lower().strip(),
            mobile_number=payload.mobile_number.strip(),
            password_hash=hash_password(payload.password),
            role_id=role_obj.id,
            account_status=AccountStatus.ACTIVE.value,
        )
        created = await self.user_repo.create_user(user)
        await self.audit.record(
            action="USER_REGISTERED",
            entity_type="user",
            entity_id=str(created.id),
            actor_user_id=created.id,
            actor_role=created.role.value,
            new_values={"email": created.email, "role": created.role.value},
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()
        return UserSummary.model_validate(created)

    async def _issue_tokens_for_user(self, user: User) -> TokenResponse:
        access_token = create_access_token(str(user.id), user.role.value)
        refresh_token = create_refresh_token(str(user.id))
        refresh_payload = decode_token(refresh_token)
        jti = str(refresh_payload["jti"])
        expires_at = datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days)
        await self.user_repo.create_session(
            UserSession(
                user_id=user.id,
                refresh_token_jti=jti,
                expires_at=expires_at,
            )
        )
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            user=UserSummary.model_validate(user),
        )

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

        if user.account_status != AccountStatus.ACTIVE.value:
            raise ForbiddenException(
                "Account is not active. Contact your administrator.", code="ACCOUNT_INACTIVE"
            )

        await self.user_repo.update_last_login(user)
        tokens = await self._issue_tokens_for_user(user)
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
        return tokens

    async def refresh(self, *, refresh_token: str) -> TokenResponse:
        try:
            payload = decode_token(refresh_token)
        except jwt.PyJWTError as exc:
            raise UnauthorizedException(
                "Invalid or expired refresh token", code="INVALID_TOKEN"
            ) from exc

        if payload.get("type") != "refresh" or not payload.get("sub") or not payload.get("jti"):
            raise UnauthorizedException("Invalid refresh token type", code="INVALID_TOKEN")

        jti = str(payload["jti"])
        session_obj = await self.user_repo.get_session_by_jti(jti)
        if session_obj is None or session_obj.revoked_at is not None:
            raise UnauthorizedException("Refresh token has been revoked", code="TOKEN_REVOKED")

        try:
            user_id = UUID(str(payload["sub"]))
        except ValueError as exc:
            raise UnauthorizedException("Invalid token subject", code="INVALID_TOKEN") from exc

        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise UnauthorizedException("User not found", code="USER_NOT_FOUND")
        if user.account_status != AccountStatus.ACTIVE.value:
            raise ForbiddenException("Account is not active", code="ACCOUNT_INACTIVE")

        await self.user_repo.revoke_session(session_obj)
        tokens = await self._issue_tokens_for_user(user)
        await self.session.commit()
        return tokens

    async def logout(self, *, user: User, refresh_token: str | None = None) -> None:
        if refresh_token:
            try:
                payload = decode_token(refresh_token)
                jti = payload.get("jti")
                if jti:
                    session_obj = await self.user_repo.get_session_by_jti(str(jti))
                    if (
                        session_obj
                        and session_obj.user_id == user.id
                        and not session_obj.revoked_at
                    ):
                        await self.user_repo.revoke_session(session_obj)
            except jwt.PyJWTError:
                pass
        await self.audit.record(
            action="USER_LOGOUT",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            actor_role=user.role.value,
        )
        await self.session.commit()

    async def get_current_context(self, *, user: User) -> CurrentUserContext:
        supervisor_brief: SupervisorBrief | None = None
        if user.role == RoleName.FIELD_SALES_EXECUTIVE:
            active_assignment = await self.assignment_repo.get_active_for_executive(user.id)
            if active_assignment is not None:
                sup = active_assignment.supervisor
                supervisor_brief = SupervisorBrief(
                    id=sup.id,
                    full_name=sup.full_name,
                    email=sup.email,
                    mobile_number=sup.mobile_number,
                )
        return CurrentUserContext(
            user=UserSummary.model_validate(user),
            assigned_supervisor=supervisor_brief,
        )

    async def update_own_profile(
        self, *, user: User, payload: UserProfileUpdate
    ) -> UserSummary:
        new_mobile = payload.mobile_number.strip()
        if new_mobile != user.mobile_number:
            existing = await self.user_repo.get_by_mobile(new_mobile)
            if existing is not None and existing.id != user.id:
                raise ConflictException("Mobile number is already in use", code="MOBILE_EXISTS")
        user.full_name = payload.full_name.strip()
        user.mobile_number = new_mobile
        await self.session.commit()
        await self.session.refresh(user)
        return UserSummary.model_validate(user)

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
