from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import RoleName, User
from app.schemas.common import ApiResponse
from app.schemas.user import ExecutiveSummary
from app.services.supervisor_service import SupervisorService

router = APIRouter(prefix="/supervisor", tags=["Sales Supervisor"])


@router.get("/my-team", response_model=ApiResponse[list[ExecutiveSummary]])
async def get_my_team(
    current_user: User = Depends(require_roles(RoleName.SALES_SUPERVISOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[ExecutiveSummary]]:
    """List only Field Sales Executives actively assigned to the authenticated Supervisor."""
    team = await SupervisorService(db).get_my_team(supervisor=current_user)
    return ApiResponse(data=team)
