from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import RoleName, User
from app.schemas.assignment import AssignmentResponse, AssignSupervisorRequest
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.user import ExecutiveSummary, SupervisorSummary
from app.services.admin_service import AdminService

router = APIRouter(prefix="/admin", tags=["Administration"])


@router.get("/supervisors", response_model=PaginatedResponse[SupervisorSummary])
async def list_supervisors(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    _: User = Depends(require_roles(RoleName.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[SupervisorSummary]:
    """List all Sales Supervisors with team counts (Sales Administrator only)."""
    items, total = await AdminService(db).list_supervisors(
        page=page, page_size=page_size, search=search
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.get("/executives", response_model=PaginatedResponse[ExecutiveSummary])
async def list_executives(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    _: User = Depends(require_roles(RoleName.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ExecutiveSummary]:
    """List all Field Sales Executives with assigned supervisor & customer count (Admin only)."""
    items, total = await AdminService(db).list_executives(
        page=page, page_size=page_size, search=search
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.post("/assignments", response_model=ApiResponse[AssignmentResponse])
async def assign_supervisor(
    payload: AssignSupervisorRequest,
    request: Request,
    actor: User = Depends(require_roles(RoleName.SALES_ADMINISTRATOR)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[AssignmentResponse]:
    """Assign or change a Field Sales Executive's active Sales Supervisor (Admin only)."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    assignment = await AdminService(db).assign_executive_to_supervisor(
        executive_id=payload.executive_id,
        supervisor_id=payload.supervisor_id,
        actor=actor,
        ip_address=ip,
        request_id=req_id,
    )
    return ApiResponse(data=assignment)
