from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.models.user import User, UserRole
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.team import (
    TeamCreate,
    TeamDetail,
    TeamMemberAssignRequest,
    TeamPerson,
    TeamSummary,
    TeamUpdate,
    TerritorySummary,
)
from app.schemas.user import UserSummary
from app.services.team_service import TeamService

router = APIRouter(prefix="/teams", tags=["Teams & Territories"])


@router.get("/territories", response_model=ApiResponse[list[TerritorySummary]])
async def list_territories(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[TerritorySummary]]:
    """List active territories."""
    territories = await TeamService(db).list_territories()
    return ApiResponse(data=territories)


@router.get("/my-team", response_model=ApiResponse[TeamDetail])
async def get_my_team(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TeamDetail]:
    """Return the authenticated supervisor's or executive's assigned team."""
    team = await TeamService(db).get_my_team(actor=current_user)
    return ApiResponse(data=team)


@router.get("/my-teams", response_model=ApiResponse[list[TeamDetail]])
async def get_my_teams(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[TeamDetail]]:
    """Every team the user belongs to or supervises (a supervisor may lead several)."""
    return ApiResponse(data=await TeamService(db).get_my_teams(actor=current_user))


@router.get("/people", response_model=ApiResponse[list[TeamPerson]])
async def list_people(
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR, UserRole.SALES_SUPERVISOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[TeamPerson]]:
    """Active supervisors and executives the user manages, to assign work to."""
    return ApiResponse(data=await TeamService(db).list_people(actor=actor))


@router.get("", response_model=PaginatedResponse[TeamSummary])
async def list_teams(
    search: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    _: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[TeamSummary]:
    """List all teams (Sales Administrator only)."""
    items, total = await TeamService(db).list_teams(search=search, page=page, page_size=page_size)
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.post("", response_model=ApiResponse[TeamSummary], status_code=status.HTTP_201_CREATED)
async def create_team(
    payload: TeamCreate,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TeamSummary]:
    """Create a sales team and optionally assign its supervisor (Sales Administrator only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    team = await TeamService(db).create_team(
        payload=payload,
        actor=actor,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=team)


@router.get("/{team_id}", response_model=ApiResponse[TeamDetail])
async def get_team_detail(
    team_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TeamDetail]:
    """Get team details. Enforces strict team isolation for supervisors and executives."""
    team = await TeamService(db).get_team_detail(team_id=team_id, actor=current_user)
    return ApiResponse(data=team)


@router.patch("/{team_id}", response_model=ApiResponse[TeamSummary])
async def update_team(
    team_id: UUID,
    payload: TeamUpdate,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[TeamSummary]:
    """Update team details or reassign supervisor (Sales Administrator only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    team = await TeamService(db).update_team(
        team_id=team_id,
        payload=payload,
        actor=actor,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=team)


@router.post("/{team_id}/members", response_model=ApiResponse[UserSummary])
async def assign_team_member(
    team_id: UUID,
    payload: TeamMemberAssignRequest,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Assign or reassign a user to a team (Sales Administrator only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    user = await TeamService(db).assign_member(
        team_id=team_id,
        user_id=payload.user_id,
        actor=actor,
        transfer_records=payload.transfer_records,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=user)


@router.delete("/{team_id}/members/{user_id}", response_model=ApiResponse[UserSummary])
async def remove_team_member(
    team_id: UUID,
    user_id: UUID,
    request: Request,
    actor: User = Depends(require_roles(UserRole.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[UserSummary]:
    """Remove an executive from a team (Sales Administrator only)."""
    user = await TeamService(db).remove_member(
        team_id=team_id,
        user_id=user_id,
        actor=actor,
        ip_address=request.client.host if request.client else None,
        request_id=getattr(request.state, "request_id", None),
    )
    return ApiResponse(data=user)
