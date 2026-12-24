from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.customer import CustomerSegment
from app.models.user import User
from app.schemas.common import ApiResponse, MessageResponse, PaginatedResponse, PaginationMeta
from app.schemas.field_ops import (
    CustomerCreate,
    CustomerSummary,
    CustomerUpdate,
    ProductSummary,
)
from app.services.field_ops_service import FieldOpsService

router = APIRouter(tags=["Customers & Products"])


@router.get("/products", response_model=ApiResponse[list[ProductSummary]])
async def list_products(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[ProductSummary]]:
    return ApiResponse(data=await FieldOpsService(db).list_products())


@router.get("/customers", response_model=PaginatedResponse[CustomerSummary])
async def list_customers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    segment: CustomerSegment | None = None,
    status_filter: str | None = Query(None, alias="status"),
    include_archived: bool = False,
    archived: bool = Query(False, description="Only archived customers"),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[CustomerSummary]:
    items, total = await FieldOpsService(db).list_customers(
        actor=actor,
        page=page,
        page_size=page_size,
        search=search,
        segment=segment,
        status=status_filter,
        include_archived=include_archived,
        archived=archived,
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.post(
    "/customers",
    response_model=ApiResponse[CustomerSummary],
    status_code=status.HTTP_201_CREATED,
)
async def create_customer(
    payload: CustomerCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    return ApiResponse(data=await FieldOpsService(db).create_customer(payload=payload, actor=actor))


@router.get("/customers/{customer_id}", response_model=ApiResponse[CustomerSummary])
async def get_customer(
    customer_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).get_customer(customer_id=customer_id, actor=actor)
    )


@router.patch("/customers/{customer_id}", response_model=ApiResponse[CustomerSummary])
async def update_customer(
    customer_id: UUID,
    payload: CustomerUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).update_customer(
            customer_id=customer_id, payload=payload, actor=actor
        )
    )


@router.post("/customers/{customer_id}/archive", response_model=ApiResponse[CustomerSummary])
async def archive_customer(
    customer_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    """Hide a customer from active lists. Visits, invoices and history are kept."""
    return ApiResponse(
        data=await FieldOpsService(db).archive_customer(customer_id=customer_id, actor=actor)
    )


@router.post("/customers/{customer_id}/restore", response_model=ApiResponse[CustomerSummary])
async def restore_customer(
    customer_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[CustomerSummary]:
    """Bring an archived customer back (supervisors and administrators)."""
    return ApiResponse(
        data=await FieldOpsService(db).restore_customer(customer_id=customer_id, actor=actor)
    )


@router.delete("/customers/{customer_id}", response_model=ApiResponse[MessageResponse])
async def delete_customer(
    customer_id: UUID,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[MessageResponse]:
    """Executives and supervisors archive. Administrators permanently delete, but only
    customers without invoices, payments or complaints."""
    deleted = await FieldOpsService(db).delete_customer(customer_id=customer_id, actor=actor)
    return ApiResponse(
        data=MessageResponse(message="Customer deleted" if deleted else "Customer archived")
    )
