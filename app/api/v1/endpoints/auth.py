from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.rate_limit import client_ip, rate_limit
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)
from app.schemas.common import ApiResponse, MessageResponse
from app.schemas.user import UserProfileUpdate, UserSummary
from app.services.auth_service import AuthService
from app.services.user_service import UserService

router = APIRouter(prefix="/auth", tags=["Authentication"])

_login_limit = rate_limit("login", lambda: settings.rate_limit_login_per_minute)
_public_limit = rate_limit("public-auth", lambda: settings.rate_limit_public_per_minute)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.post(
    "/login", response_model=ApiResponse[TokenResponse], dependencies=[Depends(_login_limit)]
)
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TokenResponse]:
    """Authenticate with email and password. Repeated failures lock the account temporarily."""
    tokens = await AuthService(db).login(
        email=payload.email,
        password=payload.password,
        ip_address=client_ip(request),
        request_id=_request_id(request),
        user_agent=request.headers.get("user-agent"),
    )
    return ApiResponse(data=tokens)


@router.post(
    "/register",
    response_model=ApiResponse[MessageResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_public_limit)],
)
async def register(
    payload: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Request an account. The account stays pending until an administrator approves it and
    assigns a role. The response is identical whether or not the email is already registered."""
    await AuthService(db).register(payload=payload, ip_address=client_ip(request))
    return ApiResponse(
        data=MessageResponse(
            message="Thanks! Your request has been received. You can sign in once an "
            "administrator approves your account."
        )
    )


@router.post("/refresh", response_model=ApiResponse[TokenResponse])
async def refresh_token(
    payload: RefreshTokenRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TokenResponse]:
    """Rotate a refresh token: the presented token is revoked and a new pair is issued."""
    tokens = await AuthService(db).refresh(
        refresh_token=payload.refresh_token,
        user_agent=request.headers.get("user-agent"),
        ip_address=client_ip(request),
    )
    return ApiResponse(data=tokens)


@router.post("/logout", response_model=ApiResponse[MessageResponse])
async def logout(
    payload: LogoutRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Revoke this device's refresh token (or every device's, with ``all_devices``)."""
    await AuthService(db).logout(
        refresh_token=payload.refresh_token, actor=current_user, all_devices=payload.all_devices
    )
    return ApiResponse(data=MessageResponse(message="Signed out"))


@router.post(
    "/forgot-password",
    response_model=ApiResponse[MessageResponse],
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_public_limit)],
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Email a single-use reset link. The response never reveals whether the email exists."""
    await AuthService(db).request_password_reset(email=payload.email, ip_address=client_ip(request))
    return ApiResponse(
        data=MessageResponse(
            message="If an active account uses that email, a reset link is on its way."
        )
    )


@router.post(
    "/reset-password",
    response_model=ApiResponse[MessageResponse],
    dependencies=[Depends(_public_limit)],
)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Set a new password with a reset token. Signs the user out on every device."""
    await AuthService(db).reset_password(
        token=payload.token, new_password=payload.new_password, ip_address=client_ip(request)
    )
    return ApiResponse(data=MessageResponse(message="Password updated. Please sign in."))


@router.get("/me", response_model=ApiResponse[UserSummary])
async def get_me(current_user: User = Depends(get_current_user)) -> ApiResponse[UserSummary]:
    """Return the authenticated user's profile and server-verified role."""
    return ApiResponse(data=UserSummary.model_validate(current_user))


@router.patch("/me", response_model=ApiResponse[UserSummary])
async def update_me(
    payload: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Update own non-privileged profile fields (name, mobile, region)."""
    updated = await UserService(db).update_own_profile(user=current_user, payload=payload)
    return ApiResponse(data=updated)


@router.post("/change-password", response_model=ApiResponse[MessageResponse])
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Change password. Every existing session (all devices) is signed out."""
    await AuthService(db).change_password(
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip_address=client_ip(request),
        request_id=_request_id(request),
    )
    return ApiResponse(data=MessageResponse(message="Password updated successfully"))
