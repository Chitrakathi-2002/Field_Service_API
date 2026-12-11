from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import RoleName, User
from app.schemas.common import ApiResponse
from app.schemas.dashboard import (
    AdminDashboardResponse,
    ExecutiveDashboardResponse,
    SupervisorDashboardResponse,
)
from app.services.dashboard_service import DashboardService

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("/admin", response_model=ApiResponse[AdminDashboardResponse])
async def get_admin_dashboard(
    _: User = Depends(require_roles(RoleName.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[AdminDashboardResponse]:
    """Return organization-wide statistics for Sales Administrator."""
    data = await DashboardService(db).get_admin_dashboard()
    return ApiResponse(data=data)


@router.get("/supervisor", response_model=ApiResponse[SupervisorDashboardResponse])
async def get_supervisor_dashboard(
    current_user: User = Depends(require_roles(RoleName.SALES_SUPERVISOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[SupervisorDashboardResponse]:
    """Return team statistics scoped strictly to the authenticated Sales Supervisor."""
    data = await DashboardService(db).get_supervisor_dashboard(supervisor=current_user)
    return ApiResponse(data=data)


@router.get("/executive", response_model=ApiResponse[ExecutiveDashboardResponse])
async def get_executive_dashboard(
    current_user: User = Depends(require_roles(RoleName.FIELD_SALES_EXECUTIVE)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ExecutiveDashboardResponse]:
    """Return personal statistics and assigned supervisor for Field Sales Executive."""
    data = await DashboardService(db).get_executive_dashboard(executive=current_user)
    return ApiResponse(data=data)
