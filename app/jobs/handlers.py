"""Job handlers. Each is idempotent or safe to retry: a job may run more than once if a worker
dies between finishing the work and recording success."""

import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import utcnow
from app.core.config import settings
from app.jobs.registry import PermanentJobError, job
from app.models.auth import PasswordResetToken, RefreshToken
from app.models.jobs import BackgroundJob, JobStatus, ScheduledJobRun

logger = logging.getLogger(__name__)


def _uuid(payload: dict[str, Any], key: str) -> UUID:
    try:
        return UUID(str(payload[key]))
    except (KeyError, ValueError) as exc:
        raise PermanentJobError(f"Payload field '{key}' is missing or not a UUID") from exc


@job("auth.password_reset_email", timeout_seconds=60)
async def password_reset_email(session: AsyncSession, payload: dict[str, Any]) -> None:
    from app.services.auth_service import AuthService

    sent = await AuthService(session).send_password_reset_email(_uuid(payload, "user_id"))
    if not sent:
        logger.info("Password reset skipped: account no longer eligible")


@job("system.test_job", timeout_seconds=30)
async def test_job(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Diagnostics only (enqueued via the non-production /system/jobs/test endpoint)."""
    if payload.get("fail"):
        raise RuntimeError("Deliberate failure requested by test job")
    logger.info("Test job completed")


@job("system.scheduler_heartbeat", timeout_seconds=10)
async def scheduler_heartbeat(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Proves end to end that the scheduler fires and the worker runs what it enqueues."""
    logger.info("Scheduler heartbeat")


@job("system.cleanup", timeout_seconds=300)
async def cleanup(session: AsyncSession, payload: dict[str, Any]) -> None:
    """Retention: finished jobs, old schedule slots, and expired auth tokens."""
    now = utcnow()
    keep = timedelta(days=settings.job_retention_days)
    results = {
        "jobs": await session.execute(
            delete(BackgroundJob).where(
                BackgroundJob.status == JobStatus.SUCCEEDED, BackgroundJob.finished_at < now - keep
            )
        ),
        # Dead jobs are kept longer: someone may still need to investigate them.
        "dead_jobs": await session.execute(
            delete(BackgroundJob).where(
                BackgroundJob.status == JobStatus.DEAD, BackgroundJob.finished_at < now - keep * 4
            )
        ),
        "schedule_runs": await session.execute(
            delete(ScheduledJobRun).where(ScheduledJobRun.triggered_at < now - keep)
        ),
        "expired_sessions": await session.execute(
            delete(RefreshToken).where(RefreshToken.expires_at < now - timedelta(days=30))
        ),
        "expired_reset_links": await session.execute(
            delete(PasswordResetToken).where(
                or_(
                    PasswordResetToken.expires_at < now - timedelta(days=7),
                    PasswordResetToken.used_at < now - timedelta(days=7),
                )
            )
        ),
    }
    await session.commit()
    logger.info(
        "Cleanup finished", extra={"deleted": {k: r.rowcount or 0 for k, r in results.items()}}
    )


# --------------------------------------------------------------------------- premium automation
# Thin wrappers: the work lives in app.services.automation so the administrator's "run now"
# endpoint and the scheduler run identical code.
async def _run_task(session: AsyncSession, task: str) -> None:
    from app.services import automation

    result = await automation.run(session, task)
    logger.info("Automation task finished", extra={"task": task, "result": result})
    if result.get("failed"):  # what worked is saved; the queue tries the rest again
        raise RuntimeError(f"{task}: {result['failed']} failed, see the log")


@job("automation.metrics", timeout_seconds=600)
async def metrics_rollup(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "metrics")


@job("automation.lead_scores", timeout_seconds=300)
async def lead_scores(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "lead_scores")


@job("automation.alerts", timeout_seconds=300)
async def alerts_evaluate(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "alerts")


@job("automation.forecast", timeout_seconds=300)
async def forecast_snapshot(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "forecast")


@job("automation.routes", timeout_seconds=600)
async def build_routes(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "routes")


@job("automation.work_reports", timeout_seconds=900)
async def build_work_reports(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "work_reports")


@job("automation.notify_frequent", timeout_seconds=120)
async def notify_frequent(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "notify_frequent")


@job("automation.notify_morning", timeout_seconds=300)
async def notify_morning(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "notify_morning")


@job("automation.notify_midmorning", timeout_seconds=300)
async def notify_midmorning(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "notify_midmorning")


@job("automation.notify_evening", timeout_seconds=300)
async def notify_evening(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "notify_evening")


@job("automation.dispatch", timeout_seconds=120)
async def dispatch_notifications(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "dispatch")


@job("automation.retention", timeout_seconds=600)
async def premium_retention(session: AsyncSession, payload: dict[str, Any]) -> None:
    await _run_task(session, "retention")
