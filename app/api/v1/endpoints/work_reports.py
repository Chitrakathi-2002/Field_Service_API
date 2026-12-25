"""Automatic work reports: what each executive did in a day, without anyone writing a report."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.params import PageNumber, PageSize, SearchText
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.models.work_report import DayStatus, Rating
from app.schemas.common import ApiResponse, PaginatedResponse, paginated
from app.services.work_reports.service import ReportFilter, WorkReportService

router = APIRouter(prefix="/work-reports", tags=["Work Reports"])


class WorkReportReview(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


@router.get("", response_model=PaginatedResponse[dict])
async def list_work_reports(
    day: date | None = Query(None, alias="date"),
    team_id: UUID | None = None,
    user_id: UUID | None = None,
    rating: Rating | None = None,
    day_status: DayStatus | None = None,
    search: SearchText = None,
    page: PageNumber = 1,
    page_size: PageSize = 15,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[dict]:
    """The reports of one day (today is live), those needing attention first. With ``user_id``
    and no ``date``: that person's saved reports, newest first. Executives see only their own."""
    items, total = await WorkReportService(db).list(
        actor=actor,
        day=day,
        filters=ReportFilter(
            team_id=team_id,
            user_id=user_id,
            rating=rating.value if rating else None,
            day_status=day_status.value if day_status else None,
            search=search,
        ),
        page=page,
        page_size=page_size,
    )
    return paginated(items, page=page, page_size=page_size, total=total)


@router.get("/summary", response_model=ApiResponse[dict])
async def work_report_summary(
    day: date | None = Query(None, alias="date"),
    team_id: UUID | None = None,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """The counts of one day; without a date, of the latest day that has saved reports."""
    return ApiResponse(
        data=await WorkReportService(db).summary(actor=actor, day=day, team_id=team_id)
    )


@router.get("/{user_id}/day/{day}", response_model=ApiResponse[dict])
async def get_work_report(
    user_id: UUID,
    day: date,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """One person's full report. The same address works for a saved day and for today."""
    return ApiResponse(
        data=await WorkReportService(db).detail(actor=actor, user_id=user_id, day=day)
    )


@router.post("/{report_id}/review", response_model=ApiResponse[dict])
async def review_work_report(
    report_id: UUID,
    payload: WorkReportReview,
    actor: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[dict]:
    """Mark as reviewed, with an optional remark the executive can read. Supervisors for their
    own team, administrators for everyone. Audited."""
    return ApiResponse(
        data=await WorkReportService(db).review(actor=actor, report_id=report_id, note=payload.note)
    )
