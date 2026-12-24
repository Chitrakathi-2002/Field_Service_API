from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.models.visit import VisitStatus
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.field_ops import (
    FollowUpComplete,
    FollowUpCreate,
    FollowUpSummary,
    VisitCreate,
    VisitStatusUpdate,
    VisitSummary,
)
from app.services.field_ops_service import FieldOpsService

router = APIRouter(tags=["Visits & Follow-Ups"])


@router.get("/visits", response_model=PaginatedResponse[VisitSummary])
async def list_visits(
    visit_date: date | None = None,
    customer_id: UUID | None = None,
    status_filter: VisitStatus | None = Query(None, alias="status"),
    search: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[VisitSummary]:
    items, total = await FieldOpsService(db).list_visits(
        actor=actor,
        visit_date=visit_date,
        customer_id=customer_id,
        status=status_filter,
        search=search,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items,
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.post(
    "/visits", response_model=ApiResponse[VisitSummary], status_code=status.HTTP_201_CREATED
)
async def create_visit(
    payload: VisitCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[VisitSummary]:
    return ApiResponse(data=await FieldOpsService(db).create_visit(payload=payload, actor=actor))


@router.patch("/visits/{visit_id}/status", response_model=ApiResponse[VisitSummary])
async def update_visit_status(
    visit_id: UUID,
    payload: VisitStatusUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[VisitSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).update_visit_status(
            visit_id=visit_id, payload=payload, actor=actor
        )
    )


@router.get("/follow-ups", response_model=PaginatedResponse[FollowUpSummary])
async def list_follow_ups(
    customer_id: UUID | None = None,
    lead_id: UUID | None = None,
    due: str | None = Query(None, pattern="^(overdue|today|upcoming|done)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[FollowUpSummary]:
    items, total = await FieldOpsService(db).list_follow_ups(
        actor=actor,
        customer_id=customer_id,
        lead_id=lead_id,
        due=due,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post(
    "/follow-ups",
    response_model=ApiResponse[FollowUpSummary],
    status_code=status.HTTP_201_CREATED,
)
async def create_follow_up(
    payload: FollowUpCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[FollowUpSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).create_follow_up(payload=payload, actor=actor)
    )


@router.post("/follow-ups/{follow_up_id}/complete", response_model=ApiResponse[FollowUpSummary])
async def complete_follow_up(
    follow_up_id: UUID,
    payload: FollowUpComplete,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[FollowUpSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).complete_follow_up(
            follow_up_id=follow_up_id, payload=payload, actor=actor
        )
    )
