from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import User, UserRole, UserStatus
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.user import (
    AdminUserCreate,
    AdminUserUpdate,
    UserApproveRequest,
    UserRejectRequest,
    UserSummary,
)
from app.services.user_service import UserService

router = APIRouter(prefix="/users", tags=["Users (Admin)"])


@router.get("", response_model=PaginatedResponse[UserSummary])
async def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    role: UserRole | None = None,
    team_id: UUID | None = None,
    is_active: bool | None = None,
    search: str | None = None,
    status_filter: UserStatus | None = Query(None, alias="status"),
    _: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[UserSummary]:
    """List all users in the organization (Sales Administrator only)."""
    items, total = await UserService(db).list_users(
        page=page,
        page_size=page_size,
        role=role,
        team_id=team_id,
        is_active=is_active,
        search=search,
        status=status_filter,
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.post("", response_model=ApiResponse[UserSummary], status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: AdminUserCreate,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Provision a new user account with an assigned role (Sales Administrator only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    user = await UserService(db).create_user(
        payload=payload,
        actor=actor,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=user)


@router.get("/{user_id}", response_model=ApiResponse[UserSummary])
async def get_user(
    user_id: UUID,
    _: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    user = await UserService(db).get_user(user_id)
    return ApiResponse(data=user)


@router.patch("/{user_id}", response_model=ApiResponse[UserSummary])
async def update_user(
    user_id: UUID,
    payload: AdminUserUpdate,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Update user role, team assignment, or activation status (Sales Administrator only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    user = await UserService(db).admin_update_user(
        user_id=user_id,
        payload=payload,
        actor=actor,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=user)


@router.post("/{user_id}/approve", response_model=ApiResponse[UserSummary])
async def approve_registration(
    user_id: UUID,
    payload: UserApproveRequest,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Approve a pending self-registration and assign its role (and optionally a team)."""
    user = await UserService(db).approve_registration(
        user_id=user_id,
        payload=payload,
        actor=actor,
        ip_address=request.client.host if request.client else None,
        request_id=getattr(request.state, "request_id", None),
    )
    return ApiResponse(data=user)


@router.post("/{user_id}/reject", response_model=ApiResponse[UserSummary])
async def reject_registration(
    user_id: UUID,
    payload: UserRejectRequest,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Reject a pending self-registration. The account can never sign in."""
    user = await UserService(db).reject_registration(
        user_id=user_id,
        payload=payload,
        actor=actor,
        ip_address=request.client.host if request.client else None,
        request_id=getattr(request.state, "request_id", None),
    )
    return ApiResponse(data=user)
