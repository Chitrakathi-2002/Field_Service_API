"""Operational endpoints for administrators: background job status.

``POST /system/jobs/test`` exists only outside production (``APP_ENV != production``); the
infrastructure tests use it to prove that jobs run, retry, dead-letter and log correctly.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import require_roles
from app.core.exceptions import NotFoundException
from app.jobs.queue import count_by_status, enqueue
from app.models.jobs import BackgroundJob, JobStatus
from app.models.user import User, UserRole
from app.schemas.common import ApiResponse, PaginatedResponse, PaginationMeta

router = APIRouter(prefix="/system", tags=["System (Admin)"])
_admin = require_roles(UserRole.SALES_ADMINISTRATOR)


class JobSummary(BaseModel):
    """Payloads are deliberately not returned (they hold ids, but keep the surface small)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    job_type: str
    status: str
    attempts: int
    max_attempts: int
    run_after: datetime
    last_error: str | None
    correlation_id: str | None
    created_at: datetime
    finished_at: datetime | None


class JobStats(BaseModel):
    by_status: dict[str, int]


class TestJobRequest(BaseModel):
    fail: bool = False
    max_attempts: int = Field(default=2, ge=1, le=5)


@router.get("/jobs", response_model=PaginatedResponse[JobSummary])
async def list_jobs(
    status_filter: JobStatus | None = Query(None, alias="status"),
    job_type: str | None = None,
    correlation_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    _: User = Depends(_admin),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[JobSummary]:
    query = select(BackgroundJob)
    if status_filter is not None:
        query = query.where(BackgroundJob.status == status_filter)
    if job_type:
        query = query.where(BackgroundJob.job_type == job_type)
    if correlation_id:
        query = query.where(BackgroundJob.correlation_id == correlation_id)
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = await db.execute(
        query.order_by(BackgroundJob.created_at.desc(), BackgroundJob.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return PaginatedResponse(
        data=[JobSummary.model_validate(j) for j in rows.scalars()],
        meta=PaginationMeta(page=page, page_size=page_size, total=total),
    )


@router.get("/jobs/stats", response_model=ApiResponse[JobStats])
async def job_stats(
    _: User = Depends(_admin), db: AsyncSession = Depends(get_db)
) -> ApiResponse[JobStats]:
    return ApiResponse(data=JobStats(by_status=await count_by_status(db)))


@router.get("/jobs/{job_id}", response_model=ApiResponse[JobSummary])
async def get_job(
    job_id: UUID, _: User = Depends(_admin), db: AsyncSession = Depends(get_db)
) -> ApiResponse[JobSummary]:
    job = await db.get(BackgroundJob, job_id)
    if job is None:
        raise NotFoundException("Job not found", code="JOB_NOT_FOUND")
    return ApiResponse(data=JobSummary.model_validate(job))


if settings.dev_tools_enabled:

    @router.post(
        "/jobs/test",
        response_model=ApiResponse[JobSummary],
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def enqueue_test_job(
        payload: TestJobRequest,
        _: User = Depends(_admin),
        db: AsyncSession = Depends(get_db),
    ) -> ApiResponse[JobSummary]:
        """Non-production only. Enqueue a job that succeeds or deliberately fails."""
        data: dict[str, Any] = {"fail": payload.fail}
        job = await enqueue(db, "system.test_job", data, max_attempts=payload.max_attempts)
        await db.commit()
        await db.refresh(job)
        return ApiResponse(data=JobSummary.model_validate(job))
