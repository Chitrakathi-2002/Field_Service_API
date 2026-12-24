from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.lead import LeadStatus
from app.models.user import User
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta
from app.schemas.field_ops import (
    LeadCreate,
    LeadStatusUpdate,
    LeadSummary,
    LeadUpdate,
    SampleTrialCreate,
    SampleTrialSummary,
)
from app.services.field_ops_service import FieldOpsService

router = APIRouter(tags=["Leads & Sample Trials"])


@router.get("/leads", response_model=PaginatedResponse[LeadSummary])
async def list_leads(
    status_filter: LeadStatus | None = Query(None, alias="status"),
    band: str | None = Query(None, pattern="^(hot|warm|cold)$"),
    search: str | None = Query(None, max_length=100),
    sort: str = Query("created", pattern="^(created|score)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[LeadSummary]:
    items, total = await FieldOpsService(db).list_leads(
        actor=actor,
        status=status_filter,
        band=band,
        search=search,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post("/leads", response_model=ApiResponse[LeadSummary], status_code=status.HTTP_201_CREATED)
async def create_lead(
    payload: LeadCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LeadSummary]:
    return ApiResponse(data=await FieldOpsService(db).create_lead(payload=payload, actor=actor))


@router.patch("/leads/{lead_id}", response_model=ApiResponse[LeadSummary])
async def update_lead(
    lead_id: UUID,
    payload: LeadUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LeadSummary]:
    """Edit value, close date, source or notes. The score is recomputed straight away."""
    return ApiResponse(
        data=await FieldOpsService(db).update_lead(lead_id=lead_id, payload=payload, actor=actor)
    )


@router.patch("/leads/{lead_id}/status", response_model=ApiResponse[LeadSummary])
async def update_lead_status(
    lead_id: UUID,
    payload: LeadStatusUpdate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[LeadSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).update_lead_status(
            lead_id=lead_id, status=payload.status, actor=actor
        )
    )


@router.get("/sample-trials", response_model=PaginatedResponse[SampleTrialSummary])
async def list_sample_trials(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[SampleTrialSummary]:
    items, total = await FieldOpsService(db).list_sample_trials(
        actor=actor, page=page, page_size=page_size
    )
    return PaginatedResponse(
        data=items, meta=PaginationMeta(page=page, page_size=page_size, total=total)
    )


@router.post(
    "/sample-trials",
    response_model=ApiResponse[SampleTrialSummary],
    status_code=status.HTTP_201_CREATED,
)
async def create_sample_trial(
    payload: SampleTrialCreate,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[SampleTrialSummary]:
    return ApiResponse(
        data=await FieldOpsService(db).create_sample_trial(payload=payload, actor=actor)
    )
