"""Role-based analytics. Every endpoint is scoped: an executive sees their own numbers (and only
their own rank), a supervisor their team, an administrator the whole organisation."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import business_day_bounds_utc, business_today
from app.core.exceptions import AppException, ForbiddenException
from app.core.scope import DataScope, resolve_scope
from app.models.billing import Invoice, Payment, PaymentStatus
from app.models.customer import Customer
from app.models.lead import Lead, LeadStatus
from app.models.performance import AlertStatus, PerformanceAlert
from app.models.user import Team, User, UserRole
from app.services.calendar_service import period_bounds
from app.services.metrics_service import (
    ALL_METRICS,
    Audience,
    MetricsService,
    aggregate,
    audience_for,
)

LEADERBOARD_METRICS = {
    "revenue_invoiced",
    "collections",
    "visits",
    "verified_visits",
    "new_customers",
    "leads_won",
    "followups_done",
    "conversion_pct",
    "verified_pct",
    "distance_km",
    "duty_minutes",
}
MAX_RANGE_DAYS = 370


def _check_range(start: date, end: date) -> None:
    if end < start:
        raise AppException("'to' must not be before 'from'", code="INVALID_RANGE")
    if (end - start).days > MAX_RANGE_DAYS:
        raise AppException("Choose a range of at most one year", code="INVALID_RANGE")


def _round(totals: dict[str, float]) -> dict[str, float]:
    return {k: round(v, 2) for k, v in totals.items()}


class AnalyticsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.metrics = MetricsService(session)

    async def _ctx(self, actor: User) -> tuple[DataScope, Audience]:
        scope = await resolve_scope(self.session, actor)
        return scope, await audience_for(self.session, scope)

    def _team_filter(self, scope: DataScope, team_id: UUID | None) -> UUID | None:
        if team_id is None:
            return None
        if scope.is_admin or team_id in scope.team_ids:
            return team_id
        raise ForbiddenException("Access denied for another team", code="TEAM_ISOLATION_DENIED")

    async def kpis(
        self,
        *,
        actor: User,
        start: date,
        end: date,
        team_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> dict[str, Any]:
        _check_range(start, end)
        scope, audience = await self._ctx(actor)
        team = self._team_filter(scope, team_id)
        if user_id is not None:
            if audience.user_ids is not None and user_id not in audience.user_ids:
                raise ForbiddenException("Access denied", code="IDOR_DENIED")
            audience = Audience(frozenset({user_id}))
        length = (end - start).days + 1
        prev_end = start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=length - 1)
        current = aggregate(
            await self.metrics.rows(audience=audience, start=start, end=end, team_id=team)
        )
        previous = aggregate(
            await self.metrics.rows(audience=audience, start=prev_start, end=prev_end, team_id=team)
        )
        change = {}
        for k, v in current.items():
            p = previous.get(k, 0.0)
            change[k] = round(100 * (v - p) / p, 1) if p else None
        return {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "previous_from": prev_start.isoformat(),
            "previous_to": prev_end.isoformat(),
            "current": _round(current),
            "previous": _round(previous),
            "change_pct": change,
        }

    async def leaderboard(
        self, *, actor: User, metric: str, start: date, end: date, team_id: UUID | None = None
    ) -> dict[str, Any]:
        if metric not in LEADERBOARD_METRICS:
            raise AppException("Unknown leaderboard metric", code="INVALID_METRIC")
        _check_range(start, end)
        scope = await resolve_scope(self.session, actor)
        team = self._team_filter(scope, team_id)
        if scope.is_executive:
            # Executives see their own rank within their team, not colleagues' numbers.
            team = actor.team_id
            audience = Audience(None)
        else:
            audience = await audience_for(self.session, scope)
        rows = await self.metrics.rows(audience=audience, start=start, end=end, team_id=team)
        per_user = self.metrics.by_user(rows)
        users = {
            u.id: u
            for u in (
                await self.session.execute(
                    select(User).where(
                        User.id.in_(list(per_user)), User.role == UserRole.FIELD_SALES_EXECUTIVE
                    )
                )
            ).scalars()
        }
        ranked = sorted(
            ((uid, per_user[uid].get(metric, 0.0)) for uid in users),
            key=lambda x: -x[1],
        )
        entries = [
            {
                "rank": i + 1,
                "user_id": str(uid),
                "name": users[uid].name,
                "team_id": str(users[uid].team_id) if users[uid].team_id else None,
                "value": round(value, 2),
            }
            for i, (uid, value) in enumerate(ranked)
        ]
        if scope.is_executive:
            mine = next((e for e in entries if e["user_id"] == str(actor.id)), None)
            return {"metric": metric, "entries": [mine] if mine else [], "team_size": len(entries)}
        return {"metric": metric, "entries": entries, "team_size": len(entries)}

    async def team_comparison(self, *, actor: User, start: date, end: date) -> list[dict[str, Any]]:
        _check_range(start, end)
        scope, audience = await self._ctx(actor)
        if scope.is_executive:
            raise ForbiddenException("Only supervisors and administrators", code="ROLE_FORBIDDEN")
        rows = await self.metrics.rows(audience=audience, start=start, end=end)
        per_team = self.metrics.by_team(rows)
        team_ids = [t for t in per_team if t is not None]
        if scope.is_supervisor:
            team_ids = [t for t in team_ids if t in scope.team_ids]
        names = (
            dict(
                (
                    await self.session.execute(
                        select(Team.id, Team.name).where(Team.id.in_(team_ids))
                    )
                ).all()
            )
            if team_ids
            else {}
        )
        return sorted(
            (
                {"team_id": str(t), "team_name": names.get(t, "Unknown"), **_round(per_team[t])}
                for t in team_ids
            ),
            key=lambda r: -r["revenue_invoiced"],
        )

    async def member_activity(
        self, *, actor: User, start: date, end: date, team_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        _check_range(start, end)
        scope, audience = await self._ctx(actor)
        if scope.is_executive:
            raise ForbiddenException("Only supervisors and administrators", code="ROLE_FORBIDDEN")
        team = self._team_filter(scope, team_id)
        rows = await self.metrics.rows(audience=audience, start=start, end=end, team_id=team)
        per_user = self.metrics.by_user(rows)
        users = {
            u.id: u
            for u in (
                await self.session.execute(
                    select(User).where(
                        User.id.in_(list(per_user)), User.role == UserRole.FIELD_SALES_EXECUTIVE
                    )
                )
            ).scalars()
        }
        late_days: dict[UUID, int] = {}
        for r in rows:
            if r["late_minutes"]:
                late_days[r["user_id"]] = late_days.get(r["user_id"], 0) + 1
        open_alerts = (
            dict(
                (
                    await self.session.execute(
                        select(PerformanceAlert.subject_user_id, func.count(PerformanceAlert.id))
                        .where(
                            PerformanceAlert.status.in_(
                                [AlertStatus.OPEN.value, AlertStatus.ACKNOWLEDGED.value]
                            ),
                            PerformanceAlert.subject_user_id.in_(list(users)),
                        )
                        .group_by(PerformanceAlert.subject_user_id)
                    )
                ).all()
            )
            if users
            else {}
        )
        return sorted(
            (
                {
                    "user_id": str(uid),
                    "name": u.name,
                    "team_id": str(u.team_id) if u.team_id else None,
                    **_round(per_user[uid]),
                    "late_days": late_days.get(uid, 0),
                    "open_alerts": int(open_alerts.get(uid, 0)),
                }
                for uid, u in users.items()
            ),
            key=lambda r: r["name"].lower(),
        )

    async def funnel(self, *, actor: User, start: date, end: date) -> dict[str, Any]:
        """Leads created in the range, by current stage and by source."""
        _check_range(start, end)
        scope = await resolve_scope(self.session, actor)
        s_utc, _ = business_day_bounds_utc(start)
        _, e_utc = business_day_bounds_utc(end)
        base = select(Lead).where(Lead.created_at >= s_utc, Lead.created_at < e_utc)
        base = scope.apply(base, Lead, owner_field="user_id")
        leads = list((await self.session.execute(base)).scalars().all())
        stage_order = [s.value for s in LeadStatus]
        stages = {s: {"count": 0, "value": 0.0} for s in stage_order}
        sources: dict[str, dict[str, int]] = {}
        for lead in leads:
            st = stages[lead.status.value]
            st["count"] += 1
            st["value"] += float(lead.deal_value or 0)
            src = (lead.source or "unknown").lower()
            agg = sources.setdefault(src, {"total": 0, "won": 0, "lost": 0})
            agg["total"] += 1
            if lead.status == LeadStatus.CONVERTED:
                agg["won"] += 1
            elif lead.status == LeadStatus.LOST:
                agg["lost"] += 1
        won = stages[LeadStatus.CONVERTED.value]["count"]
        lost = stages[LeadStatus.LOST.value]["count"]
        return {
            "total": len(leads),
            "stages": [{"stage": s, **stages[s]} for s in stage_order],
            "conversion_pct": round(100 * won / (won + lost), 1) if (won + lost) else 0.0,
            "sources": sorted(
                (
                    {
                        "source": k,
                        **v,
                        "conversion_pct": round(100 * v["won"] / (v["won"] + v["lost"]), 1)
                        if (v["won"] + v["lost"])
                        else 0.0,
                    }
                    for k, v in sources.items()
                ),
                key=lambda r: -r["total"],
            ),
        }

    async def trend(
        self,
        *,
        actor: User,
        metric: str,
        grain: str,
        periods: int,
        team_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> dict[str, Any]:
        if metric not in ALL_METRICS and metric not in ("verified_pct", "conversion_pct"):
            raise AppException("Unknown metric", code="INVALID_METRIC")
        if grain not in ("week", "month"):
            raise AppException("grain must be week or month", code="INVALID_GRAIN")
        periods = max(1, min(periods, 12))
        scope, audience = await self._ctx(actor)
        team = self._team_filter(scope, team_id)
        if user_id is not None:
            if audience.user_ids is not None and user_id not in audience.user_ids:
                raise ForbiddenException("Access denied", code="IDOR_DENIED")
            audience = Audience(frozenset({user_id}))
        today = business_today()
        bounds: list[tuple[date, date]] = []
        start, end = period_bounds(grain, today)
        for _ in range(periods):
            bounds.append((start, end))
            start, end = period_bounds(grain, start - timedelta(days=1))
        bounds.reverse()
        rows = await self.metrics.rows(
            audience=audience, start=bounds[0][0], end=min(bounds[-1][1], today), team_id=team
        )
        points = []
        for s, e in bounds:
            totals = aggregate(r for r in rows if s <= r["day"] <= e)
            points.append(
                {
                    "period_start": s.isoformat(),
                    "period_end": e.isoformat(),
                    "value": round(totals.get(metric, 0.0), 2),
                    "partial": e >= today,
                }
            )
        return {"metric": metric, "grain": grain, "points": points}

    async def ageing(self, *, actor: User) -> dict[str, Any]:
        """Outstanding (due minus collected) by days past the due date."""
        scope = await resolve_scope(self.session, actor)
        q = select(Payment).where(Payment.status != PaymentStatus.COLLECTED)
        q = scope.apply(q, Payment, owner_field="user_id")
        today = business_today()
        buckets = {"current": 0.0, "1_30": 0.0, "31_60": 0.0, "61_90": 0.0, "over_90": 0.0}
        count = 0
        for p in (await self.session.execute(q)).scalars():
            outstanding = float((p.due_amount or Decimal(0)) - (p.collected_amount or Decimal(0)))
            if outstanding <= 0:
                continue
            count += 1
            days = (today - p.due_date).days
            key = (
                "current"
                if days <= 0
                else "1_30"
                if days <= 30
                else "31_60"
                if days <= 60
                else "61_90"
                if days <= 90
                else "over_90"
            )
            buckets[key] += outstanding
        return {
            "buckets": [{"bucket": k, "amount": round(v, 2)} for k, v in buckets.items()],
            "total_outstanding": round(sum(buckets.values()), 2),
            "open_payments": count,
        }

    async def cities(self, *, actor: User, start: date, end: date) -> list[dict[str, Any]]:
        _check_range(start, end)
        scope = await resolve_scope(self.session, actor)
        if scope.is_executive:
            raise ForbiddenException("Only supervisors and administrators", code="ROLE_FORBIDDEN")
        cq = scope.apply(
            select(Customer.city, func.count(Customer.id)).where(Customer.archived_at.is_(None)),
            Customer,
            owner_field="assigned_user_id",
        ).group_by(Customer.city)
        customers = {c.strip().title(): int(n) for c, n in (await self.session.execute(cq)).all()}
        rq = scope.apply(
            select(Customer.city, func.sum(Invoice.total_amount))
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(Invoice.invoice_date >= start, Invoice.invoice_date <= end),
            Invoice,
            owner_field="user_id",
        ).group_by(Customer.city)
        revenue = {
            c.strip().title(): float(v or 0) for c, v in (await self.session.execute(rq)).all()
        }
        merged: dict[str, dict[str, Any]] = {}
        for city in set(customers) | set(revenue):
            merged[city] = {
                "city": city,
                "customers": customers.get(city, 0),
                "revenue": round(revenue.get(city, 0.0), 2),
            }
        return sorted(merged.values(), key=lambda r: (-r["revenue"], -r["customers"]))
