from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.billing import ExpenseStatus, PaymentStatus
from app.models.user import User
from app.schemas.billing_complaints import (
    ExpenseClaimCreate,
    ExpenseClaimSummary,
    ExpenseDecisionRequest,
    InvoiceCreate,
    InvoiceSummary,
    PaymentCollectRequest,
    PaymentSummary,
)
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.services.billing_complaints_service import BillingComplaintsService

router = APIRouter(tags=["Invoices, Payments & Expenses"])


@router.get("/invoices", response_model=PaginatedResponse[InvoiceSummary])
async def list_invoices(
    search: str | None = Query(None, max_length=100),
    from_date: date | None = Query(None, alias="from"),
    to_date: date | None = Query(None, alias="to"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[InvoiceSummary]:
    items, total = await BillingComplaintsService(db).list_invoices(
        actor=actor,
        search=search,
        from_date=from_date,
        to_date=to_date,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post(
    "/invoices", response_model=ApiResponse[InvoiceSummary], status_code=status.HTTP_201_CREATED
)
async def create_invoice(
    payload: InvoiceCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[InvoiceSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).create_invoice(payload=payload, actor=actor)
    )


@router.get("/payments", response_model=PaginatedResponse[PaymentSummary])
async def list_payments(
    status_filter: PaymentStatus | None = Query(None, alias="status"),
    search: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[PaymentSummary]:
    items, total = await BillingComplaintsService(db).list_payments(
        actor=actor, status=status_filter, search=search, page=page, page_size=page_size
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post("/payments/{payment_id}/collect", response_model=ApiResponse[PaymentSummary])
async def collect_payment(
    payment_id: UUID,
    payload: PaymentCollectRequest,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[PaymentSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).collect_payment(
            payment_id=payment_id, collected_amount=payload.collected_amount, actor=actor
        )
    )


@router.get("/expenses", response_model=PaginatedResponse[ExpenseClaimSummary])
async def list_expenses(
    status_filter: ExpenseStatus | None = Query(None, alias="status"),
    search: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ExpenseClaimSummary]:
    items, total = await BillingComplaintsService(db).list_expenses(
        actor=actor, status=status_filter, search=search, page=page, page_size=page_size
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post(
    "/expenses",
    response_model=ApiResponse[ExpenseClaimSummary],
    status_code=status.HTTP_201_CREATED,
)
async def create_expense(
    payload: ExpenseClaimCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ExpenseClaimSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).create_expense(payload=payload, actor=actor)
    )


@router.post("/expenses/{expense_id}/decide", response_model=ApiResponse[ExpenseClaimSummary])
async def decide_expense(
    expense_id: UUID,
    payload: ExpenseDecisionRequest,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ExpenseClaimSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).decide_expense(
            expense_id=expense_id, payload=payload, actor=actor
        )
    )
