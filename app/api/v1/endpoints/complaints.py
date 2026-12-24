from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.complaint import ComplaintStatus
from app.models.user import User
from app.schemas.billing_complaints import (
    ComplaintCommentCreate,
    ComplaintCommentSummary,
    ComplaintCreate,
    ComplaintStatusUpdate,
    ComplaintSummary,
)
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.services.billing_complaints_service import BillingComplaintsService

router = APIRouter(prefix="/complaints", tags=["Complaints"])


@router.get("", response_model=PaginatedResponse[ComplaintSummary])
async def list_complaints(
    status_filter: ComplaintStatus | None = Query(None, alias="status"),
    search: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ComplaintSummary]:
    items, total = await BillingComplaintsService(db).list_complaints(
        actor=actor, status=status_filter, search=search, page=page, page_size=page_size
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post("", response_model=ApiResponse[ComplaintSummary], status_code=status.HTTP_201_CREATED)
async def create_complaint(
    payload: ComplaintCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ComplaintSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).create_complaint(payload=payload, actor=actor)
    )


@router.patch("/{complaint_id}/status", response_model=ApiResponse[ComplaintSummary])
async def update_complaint_status(
    complaint_id: UUID,
    payload: ComplaintStatusUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ComplaintSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).update_complaint_status(
            complaint_id=complaint_id, payload=payload, actor=actor
        )
    )


@router.post(
    "/{complaint_id}/comments",
    response_model=ApiResponse[ComplaintCommentSummary],
    status_code=status.HTTP_201_CREATED,
)
async def add_complaint_comment(
    complaint_id: UUID,
    payload: ComplaintCommentCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ComplaintCommentSummary]:
    return ApiResponse(
        data=await BillingComplaintsService(db).add_complaint_comment(
            complaint_id=complaint_id, payload=payload, actor=actor
        )
    )
