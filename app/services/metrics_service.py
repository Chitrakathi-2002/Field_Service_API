"""The single definition of every activity number (per user, per business day).

Analytics, targets, performance alerts and forecasts all read through :class:`MetricsService`,
so the numbers on every screen agree. Past days are stored in ``daily_user_metrics`` (filled by
the nightly job, or lazily the first time a day is read); today is always computed live.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_day_bounds_utc, business_today, utcnow
from app.core.exceptions import ForbiddenException
from app.core.scope import DataScope
from app.models.billing import Invoice, Payment
from app.models.customer import Customer
from app.models.lead import CLOSED_LEAD_STATUSES, Lead, LeadStatus
from app.models.performance import DailyUserMetric
from app.models.tracking import Attendance, DailyRoute, LocationPing
from app.models.user import User, UserRole
from app.models.visit import FollowUp, FollowUpStatus, VerificationStatus, Visit, VisitStatus
from app.services.route_analysis import Fix, route_distance_m, usable

INT_METRICS = (
    "visits",
    "verified_visits",
    "new_customers",
    "leads_created",
    "leads_won",
    "leads_lost",
    "followups_done",
    "followups_overdue",
    "duty_minutes",
    "late_minutes",
)
MONEY_METRICS = ("pipeline_value", "revenue_invoiced", "collections")
FLOAT_METRICS = ("distance_km",)
ALL_METRICS = INT_METRICS + MONEY_METRICS + FLOAT_METRICS
# Snapshot metrics describe the state at the end of a day: they are not summed over a period.
SNAPSHOT_METRICS = ("pipeline_value", "followups_overdue")


def empty_row(user_id: UUID, team_id: UUID | None, day: date) -> dict[str, Any]:
    row: dict[str, Any] = {"user_id": user_id, "team_id": team_id, "day": day}
    for m in INT_METRICS:
        row[m] = 0
    for m in MONEY_METRICS:
        row[m] = Decimal("0")
    for m in FLOAT_METRICS:
        row[m] = 0.0
    return row


def to_number(value: Any) -> float:
    return float(value) if isinstance(value, Decimal) else float(value or 0)


def aggregate(rows: Iterable[dict[str, Any]]) -> dict[str, float]:
    """Totals over a period. Snapshot metrics take the latest day's value per user."""
    totals = {m: 0.0 for m in ALL_METRICS}
    latest: dict[UUID, dict[str, Any]] = {}
    for r in rows:
        for m in ALL_METRICS:
            if m not in SNAPSHOT_METRICS:
                totals[m] += to_number(r[m])
        prev = latest.get(r["user_id"])
        if prev is None or r["day"] > prev["day"]:
            latest[r["user_id"]] = r
    for r in latest.values():
        for m in SNAPSHOT_METRICS:
            totals[m] += to_number(r[m])
    totals["verified_pct"] = (
        round(100 * totals["verified_visits"] / totals["visits"], 1) if totals["visits"] else 0.0
    )
    totals["conversion_pct"] = (
        round(100 * totals["leads_won"] / (totals["leads_won"] + totals["leads_lost"]), 1)
        if (totals["leads_won"] + totals["leads_lost"])
        else 0.0
    )
    totals["distance_km"] = round(totals["distance_km"], 2)
    return totals


def metric_value(totals: dict[str, float], metric: str) -> float:
    """Value of a target metric from period totals."""
    mapping = {
        "revenue": "revenue_invoiced",
        "collections": "collections",
        "visits": "visits",
        "verified_visits": "verified_visits",
        "new_customers": "new_customers",
        "conversions": "leads_won",
    }
    return float(totals.get(mapping.get(metric, metric), 0.0))


@dataclass(frozen=True)
class Audience:
    """The users whose numbers an actor may see (None = everyone)."""

    user_ids: frozenset[UUID] | None

    def only(self, user_id: UUID) -> "Audience":
        """Just this person, provided the actor may see them."""
        if self.user_ids is not None and user_id not in self.user_ids:
            raise ForbiddenException("Access denied", code="IDOR_DENIED")
        return Audience(frozenset({user_id}))


async def audience_for(session: AsyncSession, scope: DataScope) -> Audience:
    if scope.is_admin:
        return Audience(None)
    if scope.is_supervisor:
        if not scope.team_ids:
            return Audience(frozenset({scope.user_id}))
        ids = (
            (await session.execute(select(User.id).where(User.team_id.in_(scope.team_ids))))
            .scalars()
            .all()
        )
        return Audience(frozenset(ids) | {scope.user_id})
    return Audience(frozenset({scope.user_id}))


class MetricsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _people(self) -> dict[UUID, User]:
        rows = (
            (
                await self.session.execute(
                    select(User).where(User.role != UserRole.SALES_ADMINISTRATOR)
                )
            )
            .scalars()
            .all()
        )
        return {u.id: u for u in rows}

    async def compute_day(self, day: date) -> list[dict[str, Any]]:
        """Every non-admin user's numbers for one business day (from the source tables)."""
        people = await self._people()
        rows = {uid: empty_row(uid, u.team_id, day) for uid, u in people.items()}
        start, end = business_day_bounds_utc(day)

        def put(uid: UUID | None, metric: str, value: Any) -> None:
            if uid is not None and uid in rows:
                rows[uid][metric] = value

        q = (
            select(
                Visit.user_id,
                func.count(Visit.id),
                func.sum(
                    case(
                        (Visit.verification_status == VerificationStatus.VERIFIED.value, 1), else_=0
                    )
                ),
            )
            .where(Visit.visit_date == day, Visit.status != VisitStatus.SKIPPED)
            .group_by(Visit.user_id)
        )
        for uid, n, verified in (await self.session.execute(q)).all():
            put(uid, "visits", int(n))
            put(uid, "verified_visits", int(verified or 0))

        q = (
            select(Customer.assigned_user_id, func.count(Customer.id))
            .where(Customer.created_at >= start, Customer.created_at < end)
            .group_by(Customer.assigned_user_id)
        )
        for uid, n in (await self.session.execute(q)).all():
            put(uid, "new_customers", int(n))

        q = (
            select(Lead.user_id, func.count(Lead.id))
            .where(Lead.created_at >= start, Lead.created_at < end)
            .group_by(Lead.user_id)
        )
        for uid, n in (await self.session.execute(q)).all():
            put(uid, "leads_created", int(n))

        q = (
            select(Lead.user_id, Lead.status, func.count(Lead.id))
            .where(
                Lead.stage_changed_at >= start,
                Lead.stage_changed_at < end,
                Lead.status.in_(CLOSED_LEAD_STATUSES),
            )
            .group_by(Lead.user_id, Lead.status)
        )
        for uid, status, n in (await self.session.execute(q)).all():
            put(
                uid,
                "leads_won" if LeadStatus(status) == LeadStatus.CONVERTED else "leads_lost",
                int(n),
            )

        q = (
            select(Lead.user_id, func.sum(Lead.deal_value))
            .where(
                Lead.created_at < end,
                or_(
                    Lead.status.notin_(CLOSED_LEAD_STATUSES),
                    Lead.stage_changed_at >= end,
                ),
            )
            .group_by(Lead.user_id)
        )
        for uid, total in (await self.session.execute(q)).all():
            put(uid, "pipeline_value", Decimal(total or 0))

        q = (
            select(Invoice.user_id, func.sum(Invoice.total_amount))
            .where(Invoice.invoice_date == day)
            .group_by(Invoice.user_id)
        )
        for uid, total in (await self.session.execute(q)).all():
            put(uid, "revenue_invoiced", Decimal(total or 0))

        # Collections are attributed to the day of the latest collection on each payment.
        q = (
            select(Payment.user_id, func.sum(Payment.collected_amount))
            .where(Payment.collected_date >= start, Payment.collected_date < end)
            .group_by(Payment.user_id)
        )
        for uid, total in (await self.session.execute(q)).all():
            put(uid, "collections", Decimal(total or 0))

        q = (
            select(FollowUp.assigned_to_user_id, func.count(FollowUp.id))
            .where(FollowUp.completed_at >= start, FollowUp.completed_at < end)
            .group_by(FollowUp.assigned_to_user_id)
        )
        for uid, n in (await self.session.execute(q)).all():
            put(uid, "followups_done", int(n))

        # Overdue on that day: due before it, not done by the end of it, not cancelled.
        q = (
            select(FollowUp.assigned_to_user_id, func.count(FollowUp.id))
            .where(
                FollowUp.scheduled_date < day,
                FollowUp.status != FollowUpStatus.CANCELLED,
                or_(
                    FollowUp.status == FollowUpStatus.SCHEDULED,
                    FollowUp.completed_at >= end,
                ),
            )
            .group_by(FollowUp.assigned_to_user_id)
        )
        for uid, n in (await self.session.execute(q)).all():
            put(uid, "followups_overdue", int(n))

        now = utcnow()
        for a in (
            await self.session.execute(select(Attendance).where(Attendance.work_date == day))
        ).scalars():
            if a.user_id not in rows or a.check_in_at is None:
                continue
            if a.worked_minutes is not None:
                minutes = a.worked_minutes
            else:
                minutes = int((now - (as_utc(a.check_in_at) or now)).total_seconds() // 60)
            put(a.user_id, "duty_minutes", max(0, minutes))
            put(a.user_id, "late_minutes", a.late_minutes)

        stored = {
            r.user_id: r.distance_m
            for r in (
                await self.session.execute(select(DailyRoute).where(DailyRoute.route_date == day))
            ).scalars()
        }
        for uid, metres in stored.items():
            put(uid, "distance_km", round(metres / 1000, 2))
        if day >= business_today() - timedelta(days=1):
            pings = (
                (
                    await self.session.execute(
                        select(LocationPing)
                        .where(LocationPing.recorded_at >= start, LocationPing.recorded_at < end)
                        .order_by(LocationPing.user_id, LocationPing.recorded_at)
                    )
                )
                .scalars()
                .all()
            )
            by_user: dict[UUID, list[Fix]] = defaultdict(list)
            for p in pings:
                if p.user_id not in stored:
                    by_user[p.user_id].append(
                        Fix(as_utc(p.recorded_at) or p.recorded_at, p.lat, p.lng, p.accuracy_m)
                    )
            for uid, fixes in by_user.items():
                put(uid, "distance_km", round(route_distance_m(usable(fixes, 50)) / 1000, 2))

        return list(rows.values())

    async def store_day(self, day: date) -> int:
        """(Re)compute and persist one past day. Idempotent."""
        computed = await self.compute_day(day)
        await self.session.execute(delete(DailyUserMetric).where(DailyUserMetric.day == day))
        now = utcnow()
        for r in computed:
            self.session.add(DailyUserMetric(**r, computed_at=now))
        await self.session.flush()
        return len(computed)

    async def rows(
        self, *, audience: Audience, start: date, end: date, team_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        """Daily rows for [start, end] restricted to the audience (and optionally one team)."""
        today = business_today()
        out: list[dict[str, Any]] = []
        past_end = min(end, today - timedelta(days=1))
        if start <= past_end:
            have = set(
                (
                    await self.session.execute(
                        select(DailyUserMetric.day)
                        .where(DailyUserMetric.day >= start, DailyUserMetric.day <= past_end)
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )
            day = start
            filled = False
            while day <= past_end:
                if day not in have:
                    await self.store_day(day)
                    filled = True
                day += timedelta(days=1)
            if filled:
                await self.session.commit()
            q = select(DailyUserMetric).where(
                DailyUserMetric.day >= start, DailyUserMetric.day <= past_end
            )
            for r in (await self.session.execute(q)).scalars():
                out.append({c: getattr(r, c) for c in ("user_id", "team_id", "day", *ALL_METRICS)})
        if start <= today <= end:
            out.extend(await self.compute_day(today))
        if audience.user_ids is not None:
            out = [r for r in out if r["user_id"] in audience.user_ids]
        if team_id is not None:
            out = [r for r in out if r["team_id"] == team_id]
        return out

    @staticmethod
    def by_user(rows: Iterable[dict[str, Any]]) -> dict[UUID, dict[str, float]]:
        grouped: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            grouped[r["user_id"]].append(r)
        return {uid: aggregate(rs) for uid, rs in grouped.items()}

    @staticmethod
    def by_team(rows: Iterable[dict[str, Any]]) -> dict[UUID | None, dict[str, float]]:
        grouped: dict[UUID | None, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            grouped[r["team_id"]].append(r)
        return {tid: aggregate(rs) for tid, rs in grouped.items()}
