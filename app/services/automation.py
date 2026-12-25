"""Scheduled work for the premium features, in one place so the worker's jobs and the
administrator's "run now" endpoint execute exactly the same code.

Every task is idempotent: notifications dedupe on their key, metrics/routes are recomputed and
overwritten, alerts are keyed by (rule, person, period), forecast snapshots by (scope, month).
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_day_bounds_utc, business_today, utcnow
from app.models.system import AuditLog
from app.models.tracking import DailyRoute, GeofenceEvent, LocationPing
from app.models.work_report import WorkReport
from app.services import notification_rules
from app.services.alert_service import AlertService
from app.services.forecast_service import ForecastService
from app.services.lead_scoring_service import LeadScoringService
from app.services.metrics_service import MetricsService
from app.services.notification_service import NotificationService
from app.services.settings_service import load_settings
from app.services.tracking_service import TrackingService
from app.services.work_reports.service import WorkReportService

Runner = Callable[[AsyncSession, bool], Awaitable[dict[str, Any]]]

# How far back the nightly roll-up repairs missing days.
METRICS_BACKFILL_DAYS = 35


async def _metrics(session: AsyncSession, force: bool) -> dict[str, Any]:
    """Store the last days' numbers again, so entries made late are counted, and fill any
    missing day in the last few weeks."""
    today = business_today()
    service = MetricsService(session)
    recent = (await load_settings(session))["work_reports.refresh_days"]
    for back in range(recent, 0, -1):
        await service.store_day(today - timedelta(days=back))
    await session.commit()
    filled = await service.fill_missing(
        today - timedelta(days=METRICS_BACKFILL_DAYS), today - timedelta(days=1)
    )
    return {"days_stored": recent + filled}


async def _lead_scores(session: AsyncSession, force: bool) -> dict[str, Any]:
    count = await LeadScoringService(session).recompute()
    await session.commit()
    return {"leads_scored": count}


async def _alerts(session: AsyncSession, force: bool) -> dict[str, Any]:
    return await AlertService(session).evaluate()


async def _forecast(session: AsyncSession, force: bool) -> dict[str, Any]:
    return await ForecastService(session).snapshot()


async def _routes(session: AsyncSession, force: bool) -> dict[str, Any]:
    """Build yesterday's (and, when forced, today's) routes and close stays left open."""
    today = business_today()
    days = [today - timedelta(days=1)] + ([today] if force else [])
    tracking = TrackingService(session)
    built = 0
    for day in days:
        start, end = business_day_bounds_utc(day)
        users = (
            (
                await session.execute(
                    select(LocationPing.user_id)
                    .distinct()
                    .where(LocationPing.recorded_at >= start, LocationPing.recorded_at < end)
                )
            )
            .scalars()
            .all()
        )
        for user_id in users:
            await tracking.build_route(user_id, day, store=True)
            built += 1
    # A stay still open from a previous day means the app stopped sending (phone off, logged
    # out); close it at the last moment the person was seen inside and mark it estimated.
    today_start, _ = business_day_bounds_utc(today)
    stale = (
        (
            await session.execute(
                select(GeofenceEvent.user_id)
                .distinct()
                .where(GeofenceEvent.exited_at.is_(None), GeofenceEvent.entered_at < today_start)
            )
        )
        .scalars()
        .all()
    )
    for user_id in stale:
        await tracking._close_open_stays(user_id, estimated=True)
    await session.commit()
    return {"routes_built": built, "stays_closed_for_users": len(stale)}


async def _work_reports(session: AsyncSession, force: bool) -> dict[str, Any]:
    return await WorkReportService(session).build_recent()


async def _dispatch(session: AsyncSession, force: bool) -> dict[str, Any]:
    return {"pushed": await NotificationService(session).dispatch()}


async def _notify_frequent(session: AsyncSession, force: bool) -> dict[str, Any]:
    return await notification_rules.run_frequent(session)


async def _notify_morning(session: AsyncSession, force: bool) -> dict[str, Any]:
    result = await notification_rules.run_morning(session)
    if force:
        result["target_pace"] = await notification_rules.target_pace(session, force=True)
    return result


async def _notify_midmorning(session: AsyncSession, force: bool) -> dict[str, Any]:
    return await notification_rules.run_midmorning(session)


async def _notify_evening(session: AsyncSession, force: bool) -> dict[str, Any]:
    return {"tomorrow_plan": await notification_rules.tomorrow_plan(session)}


async def _retention(session: AsyncSession, force: bool) -> dict[str, Any]:
    """Delete raw location pings, routes, work reports and audit entries past their retention."""
    s = await load_settings(session)
    now = utcnow()
    today = business_today()
    results = {
        "location_pings": await session.execute(
            delete(LocationPing).where(
                LocationPing.recorded_at < now - timedelta(days=s["tracking.retention_days"])
            )
        ),
        "daily_routes": await session.execute(
            delete(DailyRoute).where(
                DailyRoute.route_date < today - timedelta(days=s["tracking.route_retention_days"])
            )
        ),
        "work_reports": await session.execute(
            delete(WorkReport).where(
                WorkReport.period_end < today - timedelta(days=s["work_reports.retention_days"])
            )
        ),
    }
    out = {k: r.rowcount or 0 for k, r in results.items()}
    out["audit_logs"] = await _purge_audit(session, now - timedelta(days=s["audit.retention_days"]))
    await session.commit()
    return out


async def _purge_audit(session: AsyncSession, before: datetime) -> int:
    """The audit table refuses UPDATE/DELETE on PostgreSQL unless the maintenance flag is set
    for this transaction (see migration 0006)."""
    if session.bind.dialect.name == "postgresql":
        await session.execute(select(func.set_config("app.audit_maintenance", "on", True)))
    result = await session.execute(delete(AuditLog).where(AuditLog.created_at < before))
    return result.rowcount or 0


@dataclass(frozen=True)
class Task:
    name: str
    label: str
    runner: Runner


TASKS: dict[str, Task] = {
    t.name: t
    for t in (
        Task("metrics", "Daily metrics roll-up (last days + missing days)", _metrics),
        Task("lead_scores", "Recompute lead scores", _lead_scores),
        Task("alerts", "Evaluate performance alerts", _alerts),
        Task("forecast", "Forecast snapshot / fill actuals", _forecast),
        Task("routes", "Build daily routes, close stale stays", _routes),
        Task("work_reports", "Work reports: build new ones, update recent ones", _work_reports),
        Task("notify_frequent", "Follow-up, attendance and open-visit reminders", _notify_frequent),
        Task(
            "notify_morning",
            "Morning digests, work report summary and target pace",
            _notify_morning,
        ),
        Task("notify_midmorning", "Stale hot leads and overdue invoices", _notify_midmorning),
        Task("notify_evening", "Tomorrow's plan", _notify_evening),
        Task("dispatch", "Send pending push notifications", _dispatch),
        Task(
            "retention", "Delete expired pings, routes, work reports and audit entries", _retention
        ),
    )
}


def describe() -> list[dict[str, str]]:
    return [{"task": t.name, "label": t.label} for t in TASKS.values()]


async def run(session: AsyncSession, task: str, *, force: bool = False) -> dict[str, Any]:
    return await TASKS[task].runner(session, force)
