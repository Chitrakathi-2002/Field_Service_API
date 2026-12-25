"""Reads one business day of every executive: a few queries for everyone together, then one
report per person from what they returned.

Each entry describes the day as it was, not what happened to the record later: a claim approved
or a follow-up done the next day does not change yesterday's report.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, exists, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import as_utc, business_day_bounds_utc, business_today
from app.core.config import settings as app_settings
from app.models.billing import ExpenseClaim, Invoice, Payment, PaymentReceipt
from app.models.complaint import Complaint
from app.models.customer import Customer
from app.models.lead import CLOSED_LEAD_STATUSES, Lead, LeadStatus
from app.models.performance import DailyUserMetric, SalesTarget, TargetMetric
from app.models.tracking import (
    Attendance,
    AttendanceStatus,
    DailyRoute,
    GeofenceEvent,
    LocationPing,
)
from app.models.user import User, UserRole, UserStatus
from app.models.visit import FollowUp, FollowUpStatus, VerificationStatus, Visit, VisitStatus
from app.models.work_report import DayStatus
from app.services.calendar_service import WorkCalendar, leave_days, period_bounds
from app.services.name_lookup import names_by_id

HISTORY_DAYS = 28
MIN_HISTORY_DAYS = 10  # working days, as for the low visits alert

# Numbers taken as they are from MetricsService, so a report and Analytics never disagree.
SHARED_METRICS = (
    "visits",
    "verified_visits",
    "new_customers",
    "leads_created",
    "leads_won",
    "leads_lost",
    "revenue_invoiced",
    "collections",
    "followups_done",
    "followups_overdue",
    "late_minutes",
)
_GPS_FAILED = (
    VerificationStatus.OUTSIDE_RADIUS.value,
    VerificationStatus.MOCK_LOCATION_SUSPECTED.value,
)
_GPS_CHECKED = (VerificationStatus.VERIFIED.value, *_GPS_FAILED)


def _number(value: Any) -> Any:
    return round(float(value), 2) if isinstance(value, Decimal | float) else value


def _iso(value: datetime | None) -> str | None:
    utc = as_utc(value)
    return utc.isoformat(timespec="seconds") if utc else None


def _clock(value: datetime) -> str:
    return f"{(as_utc(value) or value).astimezone(app_settings.tz):%H:%M}"


def joined_on(user: User) -> date:
    """The day the account could first be used."""
    since = as_utc(user.approved_at or user.created_at)
    assert since is not None
    return since.astimezone(app_settings.tz).date()


@dataclass
class DayReport:
    """One person's day, before it is rated."""

    user: User
    team_id: UUID | None
    day: date
    status: str
    metrics: dict[str, Any]
    details: dict[str, list[dict[str, Any]]]


def _lists() -> dict[UUID, list[dict[str, Any]]]:
    return defaultdict(list)


@dataclass
class DayData:
    """Everything recorded on one day. ``people`` are the executives a report may be about."""

    day: date
    live: bool
    working_day: bool
    people: list[User] = field(default_factory=list)
    numbers: dict[UUID, dict[str, Any]] = field(default_factory=dict)
    attendance: dict[UUID, Attendance] = field(default_factory=dict)
    located: set[UUID] = field(default_factory=set)
    routed: set[UUID] = field(default_factory=set)
    visits: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    customers: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    leads: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    invoices: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    payments: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    follow_ups: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    complaints: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)
    expenses: dict[UUID, list[dict[str, Any]]] = field(default_factory=_lists)

    def _worked(self, uid: UUID) -> bool:
        attendance = self.attendance.get(uid)
        if attendance is not None and attendance.check_in_at is not None:
            return True
        recorded = (
            self.visits,
            self.customers,
            self.leads,
            self.invoices,
            self.payments,
            self.complaints,
            self.expenses,
        )
        return self.numbers[uid]["followups_done"] > 0 or any(uid in kind for kind in recorded)

    def is_due(self, user: User) -> bool:
        """Whether this day calls for a report. Without any entry only a working day does, and
        not the day someone joined."""
        if self._worked(user.id):
            return True
        return user.is_enabled and self.working_day and self.day > joined_on(user)

    def _status(self, attendance: Attendance | None) -> str:
        if attendance is None:
            return DayStatus.NO_RECORD.value
        if attendance.status == AttendanceStatus.LEAVE.value:
            return DayStatus.LEAVE.value
        if attendance.check_in_at is None:
            return DayStatus.NO_RECORD.value
        if attendance.check_out_at is not None:
            return DayStatus.PRESENT.value
        return DayStatus.ON_DUTY.value if self.live else DayStatus.NO_CHECKOUT.value

    def report(self, user: User) -> DayReport:
        uid = user.id
        numbers, attendance = self.numbers[uid], self.attendance.get(uid)
        status = self._status(attendance)
        checked_in = attendance is not None and attendance.check_in_at is not None
        visits, follow_ups = self.visits.get(uid, []), self.follow_ups.get(uid, [])
        due = [f for f in follow_ups if f["due"] == self.day.isoformat()]
        # Unknown is not zero: no check-out, no shared location, or a route not built yet.
        duty_known = status in (DayStatus.PRESENT, DayStatus.ON_DUTY)
        km_known = uid in self.located and (not self.live or uid in self.routed)
        metrics = {name: _number(numbers[name]) for name in SHARED_METRICS}
        metrics |= {
            "working_day": self.working_day,
            "check_in_at": _iso(attendance.check_in_at) if checked_in else None,
            "check_out_at": _iso(attendance.check_out_at) if checked_in else None,
            "note": attendance.note if attendance else None,
            "duty_minutes": numbers["duty_minutes"] if duty_known else None,
            "location_shared": uid in self.located if checked_in else None,
            "distance_km": _number(numbers["distance_km"]) if km_known else None,
            "completed_visits": sum(v["status"] == VisitStatus.COMPLETED.value for v in visits),
            "gps_checked": sum(v["gps"] in _GPS_CHECKED for v in visits),
            "gps_failed": sum(v["gps"] in _GPS_FAILED for v in visits),
            "mock_visits": sum(
                v["gps"] == VerificationStatus.MOCK_LOCATION_SUSPECTED.value for v in visits
            ),
            "followups_due": len(due),
            "followups_due_done": sum(f["done"] for f in due),
            "complaints": len(self.complaints.get(uid, [])),
            "expenses": _number(sum(e["amount"] for e in self.expenses.get(uid, [])) or 0.0),
            "expected_visits": None,
        }
        details = {
            "visits": visits,
            "customers": self.customers.get(uid, []),
            "leads": self.leads.get(uid, []),
            "invoices": self.invoices.get(uid, []),
            "payments": self.payments.get(uid, []),
            "follow_ups": follow_ups,
            "complaints": self.complaints.get(uid, []),
            "expenses": self.expenses.get(uid, []),
        }
        return DayReport(user, numbers["team_id"], self.day, status, metrics, details)


class DayReader:
    """Loads a :class:`DayData`. ``only`` limits it to these people."""

    def __init__(
        self, session: AsyncSession, calendar: WorkCalendar, only: Iterable[UUID] | None = None
    ) -> None:
        self.session = session
        self.calendar = calendar
        self.only = None if only is None else list(only)

    def _mine(self, column: ColumnElement) -> ColumnElement[bool]:
        return true() if self.only is None else column.in_(self.only)

    async def load(self, day: date, numbers: Iterable[dict[str, Any]]) -> DayData:
        """``numbers`` are the day's rows from MetricsService."""
        data = DayData(day, day == business_today(), self.calendar.is_working_day(day))
        data.numbers = {r["user_id"]: r for r in numbers}
        people = await self.session.execute(
            select(User)
            .where(
                User.role == UserRole.FIELD_SALES_EXECUTIVE,
                User.status == UserStatus.ACTIVE,
                self._mine(User.id),
            )
            .order_by(User.name, User.id)
        )
        data.people = [u for u in people.scalars() if u.id in data.numbers]
        since, until = business_day_bounds_utc(day)
        await self._duty(data, since, until)
        await self._visits(data, since, until)
        await self._sales(data, since, until)
        await self._money(data, since, until)
        await self._follow_ups(data, since, until)
        await self._other(data, since, until)
        return data

    async def _duty(self, data: DayData, since: datetime, until: datetime) -> None:
        rows = await self.session.execute(
            select(Attendance).where(
                Attendance.work_date == data.day, self._mine(Attendance.user_id)
            )
        )
        data.attendance = {a.user_id: a for a in rows.scalars()}
        routes = (
            await self.session.execute(
                select(DailyRoute.user_id, DailyRoute.ping_count).where(
                    DailyRoute.route_date == data.day, self._mine(DailyRoute.user_id)
                )
            )
        ).all()
        data.routed = {uid for uid, _ in routes}
        data.located = {uid for uid, pings in routes if pings}
        waiting = set(data.attendance) - data.routed
        if waiting:
            sent = await self.session.execute(
                select(User.id).where(
                    User.id.in_(waiting),
                    exists().where(
                        LocationPing.user_id == User.id,
                        LocationPing.recorded_at >= since,
                        LocationPing.recorded_at < until,
                    ),
                )
            )
            data.located |= set(sent.scalars())

    async def _visits(self, data: DayData, since: datetime, until: datetime) -> None:
        stays = await self.session.execute(
            select(
                GeofenceEvent.user_id,
                GeofenceEvent.customer_id,
                GeofenceEvent.visit_id,
                GeofenceEvent.dwell_seconds,
            ).where(
                GeofenceEvent.entered_at >= since,
                GeofenceEvent.entered_at < until,
                GeofenceEvent.is_pass_by.is_(False),
                GeofenceEvent.dwell_seconds.is_not(None),
                self._mine(GeofenceEvent.user_id),
            )
        )
        linked: dict[UUID, int] = defaultdict(int)
        loose: dict[tuple[UUID, UUID], int] = defaultdict(int)
        for uid, customer_id, visit_id, seconds in stays:
            if visit_id is not None:
                linked[visit_id] += seconds
            else:
                loose[uid, customer_id] += seconds
        rows = await self.session.execute(
            select(Visit, Customer.company_name)
            .join(Customer, Customer.id == Visit.customer_id)
            .where(
                Visit.visit_date == data.day,
                Visit.status != VisitStatus.SKIPPED,
                self._mine(Visit.user_id),
            )
            .order_by(Visit.visit_time, Visit.created_at, Visit.id)
        )
        for v, customer in rows:
            # A stay without a visit belongs to the first visit to that customer.
            seconds = linked.get(v.id) or loose.pop((v.user_id, v.customer_id), 0)
            data.visits[v.user_id].append(
                {
                    "time": f"{v.visit_time:%H:%M}",
                    "customer_id": str(v.customer_id),
                    "customer": customer,
                    "purpose": v.visit_purpose,
                    "status": v.status.value,
                    "gps": v.verification_status,
                    "distance_m": round(v.distance_from_customer_m)
                    if v.distance_from_customer_m is not None
                    else None,
                    "minutes": seconds // 60 if seconds else None,
                }
            )

    async def _sales(self, data: DayData, since: datetime, until: datetime) -> None:
        customers = await self.session.execute(
            select(Customer.assigned_user_id, Customer.company_name, Customer.city)
            .where(
                Customer.created_at >= since,
                Customer.created_at < until,
                Customer.assigned_user_id.is_not(None),
                self._mine(Customer.assigned_user_id),
            )
            .order_by(Customer.created_at, Customer.id)
        )
        for uid, name, city in customers:
            data.customers[uid].append({"name": name, "city": city})
        leads = await self.session.execute(
            select(Lead)
            .where(
                or_(
                    (Lead.created_at >= since) & (Lead.created_at < until),
                    (Lead.stage_changed_at >= since)
                    & (Lead.stage_changed_at < until)
                    & Lead.status.in_(CLOSED_LEAD_STATUSES),
                ),
                self._mine(Lead.user_id),
            )
            .order_by(Lead.created_at, Lead.id)
        )
        for lead in leads.scalars():
            changed, created = as_utc(lead.stage_changed_at), as_utc(lead.created_at)
            events = []
            if created is not None and since <= created < until:
                events.append("new")
            if lead.status in CLOSED_LEAD_STATUSES and changed and since <= changed < until:
                events.append("won" if lead.status == LeadStatus.CONVERTED else "lost")
            for event in events:
                data.leads[lead.user_id].append(
                    {
                        "company": lead.company_name,
                        "event": event,
                        "value": _number(lead.deal_value),
                    }
                )

    async def _money(self, data: DayData, since: datetime, until: datetime) -> None:
        invoices = await self.session.execute(
            select(
                Invoice.user_id, Invoice.invoice_number, Invoice.total_amount, Customer.company_name
            )
            .join(Customer, Customer.id == Invoice.customer_id)
            .where(Invoice.invoice_date == data.day, self._mine(Invoice.user_id))
            .order_by(Invoice.created_at, Invoice.id)
        )
        for uid, number, amount, customer in invoices:
            data.invoices[uid].append(
                {"number": number, "customer": customer, "amount": _number(amount)}
            )
        rows = (
            await self.session.execute(
                select(
                    PaymentReceipt.amount,
                    PaymentReceipt.received_at,
                    PaymentReceipt.collected_by,
                    Payment.user_id,
                    Customer.company_name,
                    Invoice.invoice_number,
                )
                .join(Payment, Payment.id == PaymentReceipt.payment_id)
                .join(Customer, Customer.id == Payment.customer_id)
                .join(Invoice, Invoice.id == Payment.invoice_id)
                .where(
                    PaymentReceipt.received_at >= since,
                    PaymentReceipt.received_at < until,
                    or_(self._mine(Payment.user_id), self._mine(PaymentReceipt.collected_by)),
                )
                .order_by(PaymentReceipt.received_at, PaymentReceipt.id)
            )
        ).all()
        # The money counts for whoever raised the invoice, as everywhere in the app. When someone
        # else collected it, both reports list it and say so.
        others = {uid for r in rows if r[2] != r[3] for uid in (r[2], r[3]) if uid}
        names = await names_by_id(self.session, User.id, User.name, others)
        for amount, at, collector, owner, customer, number in rows:
            entry = {
                "time": _clock(at),
                "customer": customer,
                "invoice": number,
                "amount": _number(amount),
                "counted": True,
                "other_person": None,
            }
            if owner is not None:
                other = names.get(collector) if collector != owner else None
                data.payments[owner].append({**entry, "other_person": other})
            if collector is not None and collector != owner:
                data.payments[collector].append(
                    {**entry, "counted": False, "other_person": names.get(owner)}
                )

    async def _follow_ups(self, data: DayData, since: datetime, until: datetime) -> None:
        """Those due that day, and older or later ones that were done on it."""
        rows = await self.session.execute(
            select(FollowUp, func.coalesce(Customer.company_name, Lead.company_name))
            .outerjoin(Customer, Customer.id == FollowUp.customer_id)
            .outerjoin(Lead, Lead.id == FollowUp.lead_id)
            .where(
                FollowUp.status != FollowUpStatus.CANCELLED,
                or_(
                    FollowUp.scheduled_date == data.day,
                    (FollowUp.completed_at >= since) & (FollowUp.completed_at < until),
                ),
                self._mine(FollowUp.assigned_to_user_id),
            )
            .order_by(FollowUp.scheduled_date, FollowUp.scheduled_time, FollowUp.id)
        )
        for f, name in rows:
            completed = as_utc(f.completed_at)
            data.follow_ups[f.assigned_to_user_id].append(
                {
                    "due": f.scheduled_date.isoformat(),
                    "time": f"{f.scheduled_time:%H:%M}",
                    "type": f.follow_up_type.value,
                    "with": name,
                    "objective": f.objective,
                    "done": completed is not None and completed < until,
                }
            )

    async def _other(self, data: DayData, since: datetime, until: datetime) -> None:
        complaints = await self.session.execute(
            select(Complaint, Customer.company_name)
            .join(Customer, Customer.id == Complaint.customer_id)
            .where(
                Complaint.created_at >= since,
                Complaint.created_at < until,
                self._mine(Complaint.user_id),
            )
            .order_by(Complaint.created_at, Complaint.id)
        )
        for c, customer in complaints:
            data.complaints[c.user_id].append(
                {
                    "number": c.complaint_number,
                    "customer": customer,
                    "type": c.complaint_type.value,
                }
            )
        expenses = await self.session.execute(
            select(ExpenseClaim)
            .where(
                ExpenseClaim.created_at >= since,
                ExpenseClaim.created_at < until,
                self._mine(ExpenseClaim.user_id),
            )
            .order_by(ExpenseClaim.created_at, ExpenseClaim.id)
        )
        for e in expenses.scalars():
            data.expenses[e.user_id].append(
                {
                    "category": e.category.value,
                    "description": e.description[:200],
                    "amount": _number(e.amount),
                }
            )


class ExpectedVisits:
    """How many visits a working day should have: the person's own visits target, or without one
    their average of the last four weeks. None when there is too little to go by."""

    def __init__(
        self,
        calendar: WorkCalendar,
        visits: dict[tuple[UUID, date], int],
        leaves: dict[UUID, set[date]],
        targets: dict[tuple[UUID, str, date], float],
    ) -> None:
        self.calendar = calendar
        self.visits = visits
        self.leaves = leaves
        self.targets = targets

    @classmethod
    async def load(
        cls, session: AsyncSession, calendar: WorkCalendar, people: set[UUID], days: list[date]
    ) -> "ExpectedVisits":
        first, last = min(days), max(days)
        rows = await session.execute(
            select(DailyUserMetric.user_id, DailyUserMetric.day, DailyUserMetric.visits).where(
                DailyUserMetric.day >= first - timedelta(days=HISTORY_DAYS),
                DailyUserMetric.day < last,
                DailyUserMetric.visits > 0,
                DailyUserMetric.user_id.in_(people),
            )
        )
        targets = await session.execute(
            select(SalesTarget).where(
                SalesTarget.metric == TargetMetric.VISITS.value,
                SalesTarget.user_id.in_(people),
                SalesTarget.period_start <= last,
                SalesTarget.period_end >= first,
            )
        )
        month_start, _ = period_bounds("month", first)
        _, month_end = period_bounds("month", last)
        leaves = await leave_days(
            session,
            people,
            min(month_start, first - timedelta(days=HISTORY_DAYS)),
            month_end + timedelta(days=6),  # the last week may run into the next month
        )
        return cls(
            calendar,
            {(uid, day): n for uid, day, n in rows},
            leaves,
            {
                (t.user_id, t.period_type, t.period_start): float(t.target_value)
                for t in targets.scalars()
            },
        )

    def _working_days(self, uid: UUID, start: date, end: date) -> int:
        off = self.leaves.get(uid, set())
        return sum(1 for d in self.calendar.working_days(start, end) if d not in off)

    def on(self, user: User, day: date) -> int | None:
        if not self.calendar.is_working_day(day):
            return None
        for period in ("week", "month"):
            start, end = period_bounds(period, day)
            target = self.targets.get((user.id, period, start))
            if target is not None:
                days = self._working_days(user.id, start, end)
                return self._whole(target, days)
        start = max(day - timedelta(days=HISTORY_DAYS), joined_on(user))
        days = self._working_days(user.id, start, day - timedelta(days=1))
        if days < MIN_HISTORY_DAYS:
            return None
        total = sum(
            self.visits.get((user.id, day - timedelta(days=back)), 0)
            for back in range(1, HISTORY_DAYS + 1)
        )
        return self._whole(total, days)

    @staticmethod
    def _whole(total: float, days: int) -> int | None:
        return int(total / days + 0.5) or None if days else None
