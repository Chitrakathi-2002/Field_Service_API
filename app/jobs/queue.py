"""Enqueue, claim and settle background jobs.

``enqueue`` only *adds* the row to the caller's session; the caller commits it together with
the business change, so a job exists if and only if that change was committed.
"""

import logging
import random
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import settings
from app.core.logging import redact_text, request_id_var
from app.models.jobs import OPEN_JOB_STATUSES, BackgroundJob, JobStatus

logger = logging.getLogger(__name__)

MAX_ERROR_CHARS = 2000


async def enqueue(
    session: AsyncSession,
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    dedupe_key: str | None = None,
    run_after: datetime | None = None,
    max_attempts: int = 5,
    correlation_id: str | None = None,
) -> BackgroundJob:
    """Add a job to the session. With ``dedupe_key``, an already-open job with the same key is
    returned instead of creating a duplicate."""
    from app.jobs.registry import get_handler

    get_handler(job_type)  # fail fast on typos

    if dedupe_key is not None:
        existing = (
            await session.execute(
                select(BackgroundJob).where(
                    BackgroundJob.dedupe_key == dedupe_key,
                    BackgroundJob.status.in_(OPEN_JOB_STATUSES),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            logger.info(
                "Duplicate job suppressed",
                extra={"job_type": job_type, "existing_job_id": str(existing.id)},
            )
            return existing

    job = BackgroundJob(
        job_type=job_type,
        payload=payload or {},
        status=JobStatus.QUEUED,
        attempts=0,
        max_attempts=max_attempts,
        run_after=run_after or utcnow(),
        correlation_id=correlation_id or request_id_var.get(),
        dedupe_key=dedupe_key,
    )
    try:
        async with session.begin_nested():
            session.add(job)
    except IntegrityError:
        # Lost a race with another enqueue of the same key: return the winner.
        existing = (
            await session.execute(
                select(BackgroundJob).where(
                    BackgroundJob.dedupe_key == dedupe_key,
                    BackgroundJob.status.in_(OPEN_JOB_STATUSES),
                )
            )
        ).scalar_one()
        return existing
    logger.info("Job enqueued", extra={"job_type": job_type, "queued_job_id": str(job.id)})
    return job


async def claim_next(session: AsyncSession, worker_id: str) -> BackgroundJob | None:
    """Atomically take the next runnable job. Concurrent workers skip each other's rows."""
    stmt = (
        select(BackgroundJob)
        .where(
            BackgroundJob.status.in_((JobStatus.QUEUED, JobStatus.RETRYING)),
            BackgroundJob.run_after <= utcnow(),
        )
        .order_by(BackgroundJob.run_after)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        await session.rollback()
        return None
    job.status = JobStatus.RUNNING
    job.attempts += 1
    job.locked_at = utcnow()
    job.locked_by = worker_id
    await session.commit()
    return job


def backoff_seconds(attempt: int) -> float:
    """Exponential backoff with jitter: ~10s, 20s, 40s ... capped at 1 hour."""
    base = min(10 * (2 ** (attempt - 1)), 3600)
    return base * random.uniform(0.8, 1.2)  # noqa: S311 - jitter, not crypto


async def mark_succeeded(session: AsyncSession, job_id: UUID) -> None:
    await session.execute(
        update(BackgroundJob)
        .where(BackgroundJob.id == job_id)
        .values(
            status=JobStatus.SUCCEEDED,
            finished_at=utcnow(),
            locked_at=None,
            locked_by=None,
            last_error=None,
            updated_at=utcnow(),
        )
    )
    await session.commit()


async def mark_failed(
    session: AsyncSession, job: BackgroundJob, error: BaseException, *, permanent: bool = False
) -> str:
    """Record a failure. Returns the new status: ``retrying`` or ``dead``."""
    message = redact_text(f"{type(error).__name__}: {error}")[:MAX_ERROR_CHARS]
    dead = permanent or job.attempts >= job.max_attempts
    values: dict[str, Any] = {
        "status": JobStatus.DEAD if dead else JobStatus.RETRYING,
        "last_error": message,
        "locked_at": None,
        "locked_by": None,
        "updated_at": utcnow(),
    }
    if dead:
        values["finished_at"] = utcnow()
    else:
        values["run_after"] = utcnow() + timedelta(seconds=backoff_seconds(job.attempts))
    await session.execute(update(BackgroundJob).where(BackgroundJob.id == job.id).values(**values))
    await session.commit()
    return values["status"]


async def requeue_stale(session: AsyncSession) -> int:
    """Jobs left ``running`` by a worker that died (crash, OOM, kill -9) go back to the queue."""
    cutoff = utcnow() - timedelta(minutes=settings.job_lock_timeout_minutes)
    result = await session.execute(
        update(BackgroundJob)
        .where(BackgroundJob.status == JobStatus.RUNNING, BackgroundJob.locked_at < cutoff)
        .values(
            status=JobStatus.RETRYING,
            locked_at=None,
            locked_by=None,
            run_after=utcnow(),
            last_error="Worker stopped while running this job; requeued",
            updated_at=utcnow(),
        )
    )
    await session.commit()
    if result.rowcount:
        logger.warning("Requeued stale jobs", extra={"count": result.rowcount})
    return result.rowcount or 0


async def count_by_status(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(
        select(BackgroundJob.status, func.count()).group_by(BackgroundJob.status)
    )
    counts = {s.value: 0 for s in JobStatus}
    counts.update({status: n for status, n in rows.all()})
    return counts
