"""Performance alerts: deterministic rules, explainable messages, a fair lifecycle.

Lifecycle: open -> acknowledged (supervisor note) -> resolved (condition cleared, automatic)
or closed (its period ended). An alert that is raised again in the next period while the
previous one was never resolved is escalated to administrators.

Fairness: no alerts for inactive users, new joiners (first ``alerts.new_joiner_days``), or
periods without enough working days; leave days and holidays do not count as working days.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_today, utcnow
from app.core.exceptions import ConflictException, ForbiddenException, NotFoundException
from app.core.formatting import format_inr
from app.core.scope import resolve_scope
from app.models.lead import Lead, LeadStatus
from app.models.notification import NotificationCategory, NotificationPriority
from app.models.performance import AlertStatus, PerformanceAlert, SalesTarget
from app.models.user import Team, User, UserRole, UserStatus
from app.models.visit import FollowUp, FollowUpStatus
from app.services.audit_service import AuditService
from app.services.calendar_service import leave_days, load_calendar, period_bounds
from app.services.metrics_service import Audience, MetricsService, aggregate
from app.services.notification_service import NotificationService
from app.services.settings_service import Settings, load_settings

ACTIVE = (AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value)


@dataclass
class Finding:
    rule_key: str
    user_id: UUID
    period_start: date
    period_end: date
    value: float
    threshold: float
    baseline: float | None
    message: str


class AlertService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------------ evaluation
    async def evaluate(self, *, today: date | None = None) -> dict[str, int]:
        today = today or business_today()
        s = await load_settings(self.session)
        week_start, week_end = period_bounds("week", today)
        month_start, month_end = period_bounds("month", today)
        people = list(
            (
                await self.session.execute(
                    select(User).where(
                        User.role == UserRole.FIELD_SALES_EXECUTIVE,
                        User.is_active.is_(True),
                        User.status == UserStatus.ACTIVE,
                    )
                )
            )
            .scalars()
            .all()
        )
        new_joiner = timedelta(days=s["alerts.new_joiner_days"])
        now = utcnow()
        eligible = [u for u in people if (as_utc(u.created_at) or now) <= now - new_joiner]
        ids = frozenset(u.id for u in eligible)

        metrics = MetricsService(self.session)
        history_start = week_start - timedelta(days=28)
        rows = (
            await metrics.rows(
                audience=Audience(ids),
                start=min(history_start, month_start - timedelta(days=31)),
                end=today,
            )
            if ids
            else []
        )
        cal = await load_calendar(self.session, history_start, month_end)
        leaves = await leave_days(self.session, set(ids), history_start, month_end)

        findings: list[Finding] = []
        for u in eligible:
            mine = [r for r in rows if r["user_id"] == u.id]
            off = leaves.get(u.id, set())
            findings.extend(
                await self._rules_for(
                    u, mine, off, cal, s, today, week_start, week_end, month_start, month_end
                )
            )

        opened = escalated = resolved = closed = 0
        fired = {(f.rule_key, f.user_id, f.period_start) for f in findings}
        for f in findings:
            existing = (
                await self.session.execute(
                    select(PerformanceAlert).where(
                        PerformanceAlert.rule_key == f.rule_key,
                        PerformanceAlert.subject_user_id == f.user_id,
                        PerformanceAlert.period_start == f.period_start,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.status == AlertStatus.RESOLVED.value:
                    existing.status = AlertStatus.OPEN.value  # the condition came back
                    existing.resolved_at = None
                existing.metric_value, existing.message = f.value, f.message
                continue
            user = next(u for u in eligible if u.id == f.user_id)
            alert = PerformanceAlert(
                rule_key=f.rule_key,
                subject_user_id=f.user_id,
                team_id=user.team_id,
                period_start=f.period_start,
                period_end=f.period_end,
                metric_value=f.value,
                threshold=f.threshold,
                baseline=f.baseline,
                message=f.message,
                status=AlertStatus.OPEN.value,
                opened_at=now,
            )
            self.session.add(alert)
            await self.session.flush()
            opened += 1
            await self._notify_opened(alert, user, s)
            if await self._was_unresolved_last_period(alert):
                alert.escalated_at = now
                escalated += 1
                await self._notify_escalated(alert, user)

        # Auto-resolve current-period alerts whose condition cleared; close ended periods.
        active = (
            (
                await self.session.execute(
                    select(PerformanceAlert).where(PerformanceAlert.status.in_(ACTIVE))
                )
            )
            .scalars()
            .all()
        )
        for a in active:
            if a.period_end < today:
                a.status = AlertStatus.CLOSED.value
                closed += 1
            elif (
                a.rule_key,
                a.subject_user_id,
                a.period_start,
            ) not in fired and a.subject_user_id in ids:
                a.status = AlertStatus.RESOLVED.value
                a.resolved_at = now
                resolved += 1
        await self.session.commit()
        return {"opened": opened, "escalated": escalated, "resolved": resolved, "closed": closed}

    async def _rules_for(
        self,
        u: User,
        rows: list[dict],
        off: set[date],
        cal,
        s: Settings,
        today: date,
        week_start: date,
        week_end: date,
        month_start: date,
        month_end: date,
    ) -> list[Finding]:
        out: list[Finding] = []
        enabled = lambda key: s.as_dict().get(f"alerts.rule.{key}", True)  # noqa: E731
        work = lambda a, b: [d for d in cal.working_days(a, b) if d not in off]  # noqa: E731
        week_days = work(week_start, today)
        week_rows = [r for r in rows if week_start <= r["day"] <= today]
        week = aggregate(week_rows)

        # Low visit activity vs the 4-week average per working day.
        if enabled("low_visits") and len(week_days) >= 2:
            hist_start = week_start - timedelta(days=28)
            hist_days = work(hist_start, week_start - timedelta(days=1))
            hist = aggregate(r for r in rows if hist_start <= r["day"] < week_start)
            if len(hist_days) >= 10 and hist["visits"] > 0:
                per_day = hist["visits"] / len(hist_days)
                expected = per_day * len(week_days)
                pct = s["alerts.low_visits_pct"]
                if week["visits"] < expected * pct / 100:
                    out.append(
                        Finding(
                            "low_visits",
                            u.id,
                            week_start,
                            week_end,
                            week["visits"],
                            pct,
                            round(expected, 1),
                            f"Visits this week: {int(week['visits'])} (expected about "
                            f"{expected:.0f} from your "
                            f"4-week average; alert below {pct}%)",
                        )
                    )

        # Revenue decline: month to date vs the same number of days last month.
        if enabled("revenue_decline") and len(work(month_start, today)) >= 5:
            mtd = aggregate(r for r in rows if month_start <= r["day"] <= today)["revenue_invoiced"]
            prev_start, _ = period_bounds("month", month_start - timedelta(days=1))
            span = (today - month_start).days
            prev_end = prev_start + timedelta(days=span)
            prev = aggregate(r for r in rows if prev_start <= r["day"] <= prev_end)[
                "revenue_invoiced"
            ]
            drop = s["alerts.revenue_drop_pct"]
            if prev > 0 and mtd <= prev * (1 - drop / 100):
                target = (
                    await self.session.execute(
                        select(SalesTarget.target_value).where(
                            SalesTarget.owner_key == f"user:{u.id}",
                            SalesTarget.period_type == "month",
                            SalesTarget.period_start == month_start,
                            SalesTarget.metric == "revenue",
                        )
                    )
                ).scalar_one_or_none()
                behind = True
                if target is not None:
                    all_days, elapsed = work(month_start, month_end), work(month_start, today)
                    expected = float(target) * len(elapsed) / len(all_days) if all_days else 0
                    behind = mtd < expected
                if behind:
                    out.append(
                        Finding(
                            "revenue_decline",
                            u.id,
                            month_start,
                            month_end,
                            mtd,
                            drop,
                            prev,
                            f"Revenue this month: {format_inr(mtd)} vs {format_inr(prev)} "
                            f"by the same day "
                            f"last month ({round(100 * (prev - mtd) / prev)}% lower)",
                        )
                    )

        # Overdue follow-ups (current state).
        if enabled("overdue_followups"):
            overdue = (
                await self.session.execute(
                    select(func.count(FollowUp.id), func.min(FollowUp.scheduled_date)).where(
                        FollowUp.assigned_to_user_id == u.id,
                        FollowUp.status == FollowUpStatus.SCHEDULED,
                        FollowUp.scheduled_date < today,
                    )
                )
            ).one()
            count, oldest = int(overdue[0] or 0), overdue[1]
            max_n, max_days = s["alerts.overdue_followups_max"], s["alerts.overdue_days_max"]
            oldest_days = (today - oldest).days if oldest else 0
            if count > max_n or oldest_days > max_days:
                out.append(
                    Finding(
                        "overdue_followups",
                        u.id,
                        week_start,
                        week_end,
                        count,
                        max_n,
                        oldest_days,
                        f"{count} overdue follow-up(s); the oldest is {oldest_days} day(s) overdue "
                        f"(alert above {max_n} or older than {max_days} days)",
                    )
                )

        # Unverified visits this week.
        if enabled("unverified_visits") and week["visits"] >= s["alerts.unverified_min_visits"]:
            unverified_pct = 100 * (week["visits"] - week["verified_visits"]) / week["visits"]
            limit = s["alerts.unverified_pct"]
            if unverified_pct > limit:
                out.append(
                    Finding(
                        "unverified_visits",
                        u.id,
                        week_start,
                        week_end,
                        round(unverified_pct, 1),
                        limit,
                        None,
                        f"{int(week['visits'] - week['verified_visits'])} of "
                        f"{int(week['visits'])} visits this week "
                        f"are not GPS-verified ({unverified_pct:.0f}%; alert above {limit}%)",
                    )
                )

        # Late check-ins this week.
        if enabled("attendance_late"):
            late = sum(1 for r in week_rows if r["late_minutes"] and r["day"] not in off)
            limit = s["alerts.late_count_week"]
            if late >= limit:
                out.append(
                    Finding(
                        "attendance_late",
                        u.id,
                        week_start,
                        week_end,
                        late,
                        limit,
                        None,
                        f"Late check-in on {late} day(s) this week (alert from {limit})",
                    )
                )

        # Stalled pipeline: open leads but no stage change for N days.
        if enabled("stalled_pipeline"):
            days = s["alerts.stalled_pipeline_days"]
            open_leads = (
                await self.session.execute(
                    select(
                        func.count(Lead.id),
                        func.max(func.coalesce(Lead.stage_changed_at, Lead.created_at)),
                    ).where(
                        Lead.user_id == u.id,
                        Lead.status.notin_([LeadStatus.CONVERTED, LeadStatus.LOST]),
                    )
                )
            ).one()
            n_open, last_change = (
                int(open_leads[0] or 0),
                as_utc(open_leads[1]) if open_leads[1] else None,
            )
            if n_open and last_change is not None and (utcnow() - last_change).days > days:
                idle = (utcnow() - last_change).days
                out.append(
                    Finding(
                        "stalled_pipeline",
                        u.id,
                        week_start,
                        week_end,
                        idle,
                        days,
                        n_open,
                        f"No stage change on any of your {n_open} open lead(s) for {idle} "
                        f"days (alert after {days})",
                    )
                )
        return out

    async def _was_unresolved_last_period(self, alert: PerformanceAlert) -> bool:
        prev = (
            await self.session.execute(
                select(PerformanceAlert)
                .where(
                    PerformanceAlert.rule_key == alert.rule_key,
                    PerformanceAlert.subject_user_id == alert.subject_user_id,
                    PerformanceAlert.period_end < alert.period_start,
                    PerformanceAlert.period_end >= alert.period_start - timedelta(days=31),
                )
                .order_by(PerformanceAlert.period_end.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return prev is not None and prev.status != AlertStatus.RESOLVED.value

    async def _notify_opened(self, alert: PerformanceAlert, user: User, s: Settings) -> None:
        svc = NotificationService(self.session, s)
        title = f"Performance alert: {alert.rule_key.replace('_', ' ')}"
        if s["alerts.notify_executive"]:
            await svc.notify(
                user_id=user.id,
                category=NotificationCategory.ALERTS.value,
                rule_key="performance_alert",
                title=title,
                body=alert.message,
                dedupe_key=f"alert:{alert.id}:exec",
                entity_type="alert",
                entity_id=str(alert.id),
                route="/alerts",
            )
        if user.team_id is not None:
            sup = (
                await self.session.execute(
                    select(Team.supervisor_id).where(Team.id == user.team_id)
                )
            ).scalar_one_or_none()
            if sup is not None:
                await svc.notify(
                    user_id=sup,
                    category=NotificationCategory.ALERTS.value,
                    rule_key="performance_alert",
                    title=f"{user.name}: {alert.rule_key.replace('_', ' ')}",
                    body=alert.message,
                    dedupe_key=f"alert:{alert.id}:supervisor",
                    entity_type="alert",
                    entity_id=str(alert.id),
                    route="/alerts",
                )

    async def _notify_escalated(self, alert: PerformanceAlert, user: User) -> None:
        admins = (
            (
                await self.session.execute(
                    select(User.id).where(
                        User.role == UserRole.SALES_ADMINISTRATOR, User.is_active.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
        svc = NotificationService(self.session)
        for admin_id in admins:
            await svc.notify(
                user_id=admin_id,
                category=NotificationCategory.ALERTS.value,
                rule_key="performance_alert",
                title=f"Escalated: {user.name} — {alert.rule_key.replace('_', ' ')}",
                body=f"Unresolved for two periods. {alert.message}",
                dedupe_key=f"alert:{alert.id}:escalated:{admin_id}",
                entity_type="alert",
                entity_id=str(alert.id),
                route="/alerts",
                priority=NotificationPriority.NORMAL.value,
            )

    # ------------------------------------------------------------------ API
    async def list(
        self, *, actor: User, status: str | None, user_id: UUID | None, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        scope = await resolve_scope(self.session, actor)
        q = select(PerformanceAlert, User).join(User, User.id == PerformanceAlert.subject_user_id)
        if scope.is_supervisor:
            if not scope.team_ids:
                return [], 0
            q = q.where(PerformanceAlert.team_id.in_(scope.team_ids))
        elif scope.is_executive:
            q = q.where(PerformanceAlert.subject_user_id == actor.id)
        if status == "active":
            q = q.where(PerformanceAlert.status.in_(ACTIVE))
        elif status:
            q = q.where(PerformanceAlert.status == status)
        if user_id is not None:
            q = q.where(PerformanceAlert.subject_user_id == user_id)
        total = int(
            (
                await self.session.execute(select(func.count()).select_from(q.subquery()))
            ).scalar_one()
        )
        rows = (
            await self.session.execute(
                q.order_by(PerformanceAlert.opened_at.desc(), PerformanceAlert.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        return [self._out(a, u) for a, u in rows], total

    @staticmethod
    def _out(a: PerformanceAlert, u: User) -> dict[str, Any]:
        return {
            "id": str(a.id),
            "rule_key": a.rule_key,
            "user_id": str(u.id),
            "user_name": u.name,
            "team_id": str(a.team_id) if a.team_id else None,
            "period_start": a.period_start.isoformat(),
            "period_end": a.period_end.isoformat(),
            "metric_value": a.metric_value,
            "threshold": a.threshold,
            "baseline": a.baseline,
            "message": a.message,
            "status": a.status,
            "opened_at": as_utc(a.opened_at).isoformat(),
            "acknowledged_at": as_utc(a.acknowledged_at).isoformat() if a.acknowledged_at else None,
            "note": a.note,
            "resolved_at": as_utc(a.resolved_at).isoformat() if a.resolved_at else None,
            "escalated": a.escalated_at is not None,
        }

    async def acknowledge(self, *, actor: User, alert_id: UUID, note: str | None) -> dict[str, Any]:
        alert = await self.session.get(PerformanceAlert, alert_id)
        if alert is None:
            raise NotFoundException("Alert not found", code="ALERT_NOT_FOUND")
        scope = await resolve_scope(self.session, actor)
        if scope.is_executive:
            raise ForbiddenException("Your supervisor acknowledges alerts", code="ROLE_FORBIDDEN")
        scope.assert_access(owner_id=alert.subject_user_id, team_id=alert.team_id)
        if alert.status not in ACTIVE:
            raise ConflictException("This alert is no longer open", code="ALERT_NOT_OPEN")
        alert.status = AlertStatus.ACKNOWLEDGED.value
        alert.acknowledged_by = actor.id
        alert.acknowledged_at = utcnow()
        alert.note = (note or "").strip() or None
        await AuditService(self.session).record(
            action="ALERT_ACKNOWLEDGED",
            entity_type="alert",
            entity_id=str(alert.id),
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            new_values={"note": alert.note},
        )
        await self.session.commit()
        user = await self.session.get(User, alert.subject_user_id)
        assert user is not None
        return self._out(alert, user)
