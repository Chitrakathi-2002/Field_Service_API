from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import User, UserRole
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.user import AdminUserCreate, AdminUserUpdate, UserSummary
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
