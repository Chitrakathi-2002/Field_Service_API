from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.user import RoleName, User
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.customer import CustomerCreate, CustomerSummary
from app.services.customer_service import CustomerService

router = APIRouter(prefix="/customers", tags=["Customers"])


@router.post("", response_model=ApiResponse[CustomerSummary], status_code=status.HTTP_201_CREATED)
async def create_customer(
    payload: CustomerCreate,
    request: Request,
    actor: User = Depends(require_roles(RoleName.FIELD_SALES_EXECUTIVE)),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    """Create a new customer owned by the authenticated Field Sales Executive."""
    ip = request.client.host if request.client else None
    req_id = getattr(request.state, "request_id", None)
    customer = await CustomerService(db).create_customer(
        payload=payload, actor=actor, ip_address=ip, request_id=req_id
    )
    return ApiResponse(data=customer)


@router.get("/my", response_model=PaginatedResponse[CustomerSummary])
async def list_my_customers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    actor: User = Depends(require_roles(RoleName.FIELD_SALES_EXECUTIVE)),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[CustomerSummary]:
    """List customers created by the authenticated Field Sales Executive."""
    items, total = await CustomerService(db).list_my_customers(
        actor=actor, page=page, page_size=page_size
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )
