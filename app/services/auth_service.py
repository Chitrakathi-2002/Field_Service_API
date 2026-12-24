import logging
from datetime import timedelta
from uuid import UUID

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, utcnow
from app.core.config import settings
from app.core.exceptions import (
    AppException,
    ForbiddenException,
    TooManyAttemptsException,
    UnauthorizedException,
)
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_url_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.models.auth import PasswordResetToken, RefreshToken
from app.models.user import User, UserRole, UserStatus
from app.repositories.token_repository import TokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import RegisterRequest, TokenResponse
from app.schemas.user import UserSummary
from app.services.audit_service import AuditService
from app.services.email_service import EmailService
from app.services.notices import Notices

logger = logging.getLogger(__name__)


def ensure_can_authenticate(user: User) -> None:
    """Raise if the account may not hold a session (shared by login, refresh, and each request)."""
    if user.status == UserStatus.PENDING:
        raise ForbiddenException(
            "Your registration is awaiting administrator approval.", code="ACCOUNT_PENDING"
        )
    if user.status == UserStatus.REJECTED:
        raise ForbiddenException(
            "Your registration was not approved. Contact your administrator.",
            code="ACCOUNT_REJECTED",
        )
    if not user.is_active:
        raise ForbiddenException(
            "Account is deactivated. Contact your administrator.", code="ACCOUNT_INACTIVE"
        )


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.user_repo = UserRepository(session)
        self.tokens = TokenRepository(session)
        self.audit = AuditService(session)
        self.email = EmailService()

    # ------------------------------------------------------------------ session issuing
    async def _issue_tokens(
        self, user: User, *, user_agent: str | None = None, ip_address: str | None = None
    ) -> tuple[TokenResponse, UUID]:
        refresh = create_refresh_token(str(user.id))
        await self.tokens.add_refresh_token(
            RefreshToken(
                id=refresh.jti,
                user_id=user.id,
                expires_at=refresh.expires_at,
                user_agent=(user_agent or "")[:255] or None,
                ip_address=ip_address,
            )
        )
        response = TokenResponse(
            access_token=create_access_token(str(user.id), user.role.value),
            refresh_token=refresh.token,
            expires_in=settings.access_token_expire_minutes * 60,
            user=UserSummary.model_validate(user),
        )
        return response, refresh.jti

    # ------------------------------------------------------------------ login
    async def login(
        self,
        *,
        email: str,
        password: str,
        ip_address: str | None = None,
        request_id: str | None = None,
        user_agent: str | None = None,
    ) -> TokenResponse:
        user = await self.user_repo.get_by_email(email)
        now = utcnow()

        if user is not None and user.locked_until and as_utc(user.locked_until) > now:
            raise TooManyAttemptsException(
                "Too many failed sign-in attempts. Try again later or reset your password."
            )

        if not verify_password(password, user.password_hash if user else None):
            if user is not None:
                await self._register_failed_login(user, ip_address, request_id)
            raise UnauthorizedException("Invalid email or password", code="INVALID_CREDENTIALS")

        assert user is not None
        ensure_can_authenticate(user)

        user.failed_login_attempts = 0
        user.locked_until = None
        await self.user_repo.update_last_login(user)
        tokens, _ = await self._issue_tokens(user, user_agent=user_agent, ip_address=ip_address)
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

    async def _register_failed_login(
        self, user: User, ip_address: str | None, request_id: str | None
    ) -> None:
        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
        locked = user.failed_login_attempts >= settings.login_max_failed_attempts
        if locked:
            user.locked_until = utcnow() + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_login_attempts = 0
        logger.warning(
            "Account locked after failed logins" if locked else "Login failed",
            extra={
                "event": "auth.locked" if locked else "auth.login_failed",
                "target_user_id": str(user.id),
            },
        )
        await self.audit.record(
            action="USER_LOCKED_OUT" if locked else "USER_LOGIN_FAILED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            actor_role=user.role.value,
            ip_address=ip_address,
            request_id=request_id,
        )
        await self.session.commit()

    # ------------------------------------------------------------------ refresh / logout
    async def _load_refresh(self, refresh_token: str) -> tuple[RefreshToken | None, UUID]:
        try:
            payload = decode_token(refresh_token)
        except jwt.PyJWTError as exc:
            raise UnauthorizedException(
                "Invalid or expired refresh token", code="INVALID_TOKEN"
            ) from exc
        if payload.get("type") != "refresh" or not payload.get("sub") or not payload.get("jti"):
            raise UnauthorizedException("Invalid refresh token type", code="INVALID_TOKEN")
        try:
            user_id = UUID(str(payload["sub"]))
            jti = UUID(str(payload["jti"]))
        except ValueError as exc:
            raise UnauthorizedException("Invalid token subject", code="INVALID_TOKEN") from exc
        record = await self.tokens.get_refresh_token(jti)
        if record is not None and record.user_id != user_id:
            raise UnauthorizedException("Invalid refresh token", code="INVALID_TOKEN")
        return record, user_id

    async def refresh(
        self, *, refresh_token: str, user_agent: str | None = None, ip_address: str | None = None
    ) -> TokenResponse:
        record, user_id = await self._load_refresh(refresh_token)
        if record is None:
            raise UnauthorizedException("Refresh token not recognised", code="INVALID_TOKEN")

        if record.revoked_at is not None:
            # A rotated/revoked token was replayed: assume it was stolen and end every session.
            revoked = await self.tokens.revoke_all_for_user(user_id)
            logger.warning(
                "Refresh token reuse detected; all sessions revoked",
                extra={
                    "event": "auth.token_reuse",
                    "target_user_id": str(user_id),
                    "sessions_revoked": revoked,
                },
            )
            await self.audit.record(
                action="REFRESH_TOKEN_REUSE_DETECTED",
                entity_type="user",
                entity_id=str(user_id),
                actor_user_id=user_id,
                new_values={"sessions_revoked": revoked},
                ip_address=ip_address,
            )
            await self.session.commit()
            raise UnauthorizedException(
                "Session is no longer valid. Please sign in again.", code="TOKEN_REUSED"
            )

        user = await self.user_repo.get_by_id(user_id)
        if user is None:
            raise UnauthorizedException("User not found", code="USER_NOT_FOUND")
        ensure_can_authenticate(user)

        tokens, new_jti = await self._issue_tokens(
            user, user_agent=user_agent, ip_address=ip_address
        )
        record.revoked_at = utcnow()
        record.replaced_by = new_jti
        await self.session.commit()
        return tokens

    async def logout(self, *, refresh_token: str, actor: User, all_devices: bool = False) -> None:
        if all_devices:
            await self.tokens.revoke_all_for_user(actor.id)
        else:
            try:
                record, user_id = await self._load_refresh(refresh_token)
            except UnauthorizedException:
                record, user_id = None, actor.id
            if record is not None and user_id == actor.id and record.revoked_at is None:
                record.revoked_at = utcnow()
        await self.audit.record(
            action="USER_LOGOUT",
            entity_type="user",
            entity_id=str(actor.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"all_devices": all_devices},
        )
        await self.session.commit()

    # ------------------------------------------------------------------ registration
    async def register(self, *, payload: RegisterRequest, ip_address: str | None = None) -> None:
        """Create a PENDING account. Always behaves the same way to the caller so the endpoint
        cannot be used to discover which emails or mobiles are registered."""
        email = payload.email.lower().strip()
        mobile = payload.mobile.strip()
        if (
            await self.user_repo.get_by_email(email) is not None
            or await self.user_repo.get_by_mobile(mobile) is not None
        ):
            await self.audit.record(
                action="REGISTRATION_DUPLICATE_IGNORED",
                entity_type="user",
                new_values={"email": email},
                ip_address=ip_address,
            )
            await self.session.commit()
            return

        user = User(
            name=payload.name.strip(),
            email=email,
            mobile=mobile,
            password_hash=hash_password(payload.password),
            # Placeholder only: a pending account cannot authenticate, and the administrator
            # chooses the real role when approving.
            role=UserRole.FIELD_SALES_EXECUTIVE,
            status=UserStatus.PENDING,
            is_active=True,
            password_changed_at=utcnow(),
        )
        await self.user_repo.create_user(user)
        await self.audit.record(
            action="USER_REGISTERED",
            entity_type="user",
            entity_id=str(user.id),
            new_values={"email": email},
            ip_address=ip_address,
        )
        await Notices(self.session).access_requested(user)
        await self.session.commit()

    # ------------------------------------------------------------------ passwords
    async def _set_password(self, user: User, new_password: str) -> None:
        await self.user_repo.update_password_hash(user, hash_password(new_password))
        user.password_changed_at = utcnow()
        user.failed_login_attempts = 0
        user.locked_until = None
        await self.tokens.revoke_all_for_user(user.id)
        await self.tokens.invalidate_open_reset_tokens(user.id)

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
        if current_password == new_password:
            raise AppException(
                "New password must be different from the current one", code="PASSWORD_REUSED"
            )

        await self._set_password(user, new_password)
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

    async def request_password_reset(self, *, email: str, ip_address: str | None = None) -> bool:
        """Queue a reset email if the account is eligible. Returns whether a job was queued.

        The HTTP request never talks to SMTP and never sees the token: the worker generates the
        token and sends the email (``auth.password_reset_email``). Repeated requests within the
        same few minutes collapse into one job via the dedupe key.
        """
        from app.jobs.queue import enqueue

        user = await self.user_repo.get_by_email(email)
        if user is None or user.status != UserStatus.ACTIVE or not user.is_active:
            return False

        await enqueue(
            self.session,
            "auth.password_reset_email",
            {"user_id": str(user.id)},
            dedupe_key=f"password-reset:{user.id}",
            max_attempts=4,
        )
        await self.audit.record(
            action="PASSWORD_RESET_REQUESTED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            ip_address=ip_address,
        )
        await self.session.commit()
        return True

    async def issue_password_reset(self, user_id: UUID) -> tuple[User, str] | None:
        """Create a fresh single-use reset token (invalidating older ones). Returns the user and
        the raw token, which must only ever go into the email. Called by the worker."""
        user = await self.user_repo.get_by_id(user_id)
        if user is None or user.status != UserStatus.ACTIVE or not user.is_active:
            return None
        await self.tokens.invalidate_open_reset_tokens(user.id)
        raw = generate_url_token()
        await self.tokens.add_reset_token(
            PasswordResetToken(
                user_id=user.id,
                token_hash=hash_token(raw),
                expires_at=utcnow() + timedelta(minutes=settings.password_reset_token_minutes),
            )
        )
        await self.session.commit()
        return user, raw

    async def send_password_reset_email(self, user_id: UUID) -> bool:
        issued = await self.issue_password_reset(user_id)
        if issued is None:
            return False
        user, raw = issued
        # The web app uses hash URLs. The fragment also keeps the token out of server logs.
        link = f"{settings.public_app_url.rstrip('/')}/#/reset-password?token={raw}"
        await self.email.send(
            to=user.email,
            subject="Reset your Field Service password",
            text=(
                f"Hello {user.name},\n\n"
                "We received a request to reset your password. Open the link below, or paste "
                "the code into the app, within "
                f"{settings.password_reset_token_minutes} minutes:\n\n{link}\n\nCode: {raw}\n\n"
                "If you did not request this, you can ignore this email; your password will "
                "not change."
            ),
        )
        return True

    async def reset_password(
        self, *, token: str, new_password: str, ip_address: str | None = None
    ) -> None:
        record = await self.tokens.get_reset_token_by_hash(hash_token(token))
        if record is None or record.used_at is not None or as_utc(record.expires_at) <= utcnow():
            raise AppException(
                "This reset link is invalid or has expired. Request a new one.",
                code="RESET_TOKEN_INVALID",
            )
        user = await self.user_repo.get_by_id(record.user_id)
        if user is None:
            raise AppException("This reset link is invalid.", code="RESET_TOKEN_INVALID")

        record.used_at = utcnow()
        await self._set_password(user, new_password)
        await self.audit.record(
            action="PASSWORD_RESET_COMPLETED",
            entity_type="user",
            entity_id=str(user.id),
            actor_user_id=user.id,
            ip_address=ip_address,
        )
        await self.session.commit()
