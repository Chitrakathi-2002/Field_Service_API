from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.auth import ChangePasswordRequest, LoginRequest, RefreshTokenRequest, TokenResponse
from app.schemas.common import ApiResponse, MessageResponse
from app.schemas.user import UserProfileUpdate, UserSummary
from app.services.auth_service import AuthService
from app.services.user_service import UserService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/login", response_model=ApiResponse[TokenResponse])
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TokenResponse]:
    """Authenticate user with email & password and issue JWT tokens."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    tokens = await AuthService(db).login(
        email=payload.email,
        password=payload.password,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=tokens)


@router.post("/refresh", response_model=ApiResponse[TokenResponse])
async def refresh_token(
    payload: RefreshTokenRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TokenResponse]:
    """Exchange a valid refresh token for a fresh access/refresh token pair."""
    tokens = await AuthService(db).refresh(refresh_token=payload.refresh_token)
    return ApiResponse(data=tokens)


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
    """Change password for the currently authenticated user."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    await AuthService(db).change_password(
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=MessageResponse(message="Password updated successfully"))
