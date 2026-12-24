"""The rows of each report. Every query goes through the actor's DataScope, so a download never
shows more than the screens do. Each function reads at most ``limit`` rows; the caller asks for
one more than it accepts, to tell "too many" apart from "just enough"."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.clock import as_utc, business_day_bounds_utc, business_today
from app.core.config import settings
from app.core.scope import DataScope
from app.models.billing import ExpenseClaim, ExpenseStatus, Invoice, Payment, PaymentStatus
from app.models.customer import Customer
from app.models.tracking import Attendance, AttendanceStatus
from app.models.user import Team, User
from app.reports.table import Column, Table
from app.repositories.base import contains, customer_named, user_named
from app.repositories.user_repository import UserRepository
from app.services.calendar_service import load_calendar

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class ReportFilters:
    start: date
    end: date
    team_id: UUID | None = None
    user_id: UUID | None = None
    status: str | None = None
    search: str | None = None


@dataclass(frozen=True)
class ReportContext:
    session: AsyncSession
    actor: User
    scope: DataScope
    filters: ReportFilters
    limit: int


def _narrow(query: Select, model: type, f: ReportFilters) -> Select:
    if f.team_id is not None:
        query = query.where(model.team_id == f.team_id)
    if f.user_id is not None:
        query = query.where(model.user_id == f.user_id)
    return query


def _local(value: datetime | None) -> datetime | None:
    """Business time without a zone: Excel has no time zones."""
    utc = as_utc(value)
    return utc.astimezone(settings.tz).replace(tzinfo=None) if utc else None


def _label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def _count_and_sum(title: str, label: str, groups: dict[str, list[Decimal]]) -> Table:
    return Table(
        title,
        [
            Column(label, width=24),
            Column("Count", "int", 9, total=True),
            Column("Amount (₹)", "money", 18, total=True),
        ],
        [(name, len(amounts), sum(amounts, ZERO)) for name, amounts in groups.items() if amounts],
    )


# ---------------------------------------------------------------------- invoices
async def invoices(ctx: ReportContext) -> tuple[Table, list[Table]]:
    f = ctx.filters
    paid = (
        select(
            Payment.invoice_id,
            func.sum(Payment.collected_amount).label("received"),
            func.min(Payment.due_date).label("due_date"),
        )
        .group_by(Payment.invoice_id)
        .subquery()
    )
    query = (
        select(
            Invoice.invoice_number,
            Invoice.invoice_date,
            Customer.company_name,
            Customer.city,
            User.name,
            Team.name,
            Invoice.total_amount,
            paid.c.received,
            paid.c.due_date,
        )
        .join(Customer, Customer.id == Invoice.customer_id)
        .join(User, User.id == Invoice.user_id)
        .outerjoin(Team, Team.id == Invoice.team_id)
        .outerjoin(paid, paid.c.invoice_id == Invoice.id)
        .where(Invoice.invoice_date >= f.start, Invoice.invoice_date <= f.end)
        .order_by(Invoice.invoice_date, Invoice.invoice_number)
    )
    query = _narrow(ctx.scope.apply_to_customer_records(query, Invoice), Invoice, f)
    if f.search:  # the same fields as the Invoices screen
        query = query.where(
            or_(
                contains(f.search, Invoice.invoice_number),
                customer_named(f.search, Invoice.customer_id),
                user_named(f.search, Invoice.user_id),
            )
        )
    today = business_today()
    rows: list[Sequence] = []
    by_status: dict[str, list[Decimal]] = {
        s: [] for s in ("Paid", "Part paid", "Not paid", "Overdue")
    }
    for number, day, customer, city, person, team, total, received, due in (
        await ctx.session.execute(query.limit(ctx.limit))
    ).all():
        received = received or ZERO
        balance = max(total - received, ZERO)
        if balance == 0:
            status = "Paid"
        elif due is not None and due < today:
            status = "Overdue"
        else:
            status = "Part paid" if received else "Not paid"
        by_status[status].append(total)
        rows.append((number, day, customer, city, person, team, total, received, balance, status))
    table = Table(
        "Invoices",
        [
            Column("Invoice no", width=17),
            Column("Date", "date", 13),
            Column("Customer", width=32),
            Column("City", width=14),
            Column("Executive", width=20),
            Column("Team", width=16),
            Column("Total (₹)", "money", 16, total=True),
            Column("Received (₹)", "money", 16, total=True),
            Column("Balance (₹)", "money", 16, total=True),
            Column("Status", width=11),
        ],
        rows,
    )
    return table, [_count_and_sum("By status", "Status", by_status)]


# ---------------------------------------------------------------------- outstanding
_AGES = ("Not due yet", "1-30 days", "31-60 days", "61-90 days", "Over 90 days")


def _age(days: int) -> str:
    """The same steps as the ageing chart on the Analytics screen."""
    if days <= 0:
        return _AGES[0]
    return (
        _AGES[1] if days <= 30 else _AGES[2] if days <= 60 else _AGES[3] if days <= 90 else _AGES[4]
    )


async def outstanding(ctx: ReportContext) -> tuple[Table, list[Table]]:
    """Money still to collect today, longest overdue first. It has no period."""
    f, today = ctx.filters, business_today()
    query = (
        select(
            Customer.company_name,
            Customer.city,
            Customer.mobile,
            Invoice.invoice_number,
            Invoice.invoice_date,
            Payment.due_date,
            Payment.due_amount,
            Payment.collected_amount,
            User.name,
        )
        .join(Customer, Customer.id == Payment.customer_id)
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .outerjoin(User, User.id == Payment.user_id)
        .where(
            Payment.status != PaymentStatus.COLLECTED, Payment.due_amount > Payment.collected_amount
        )
        .order_by(Payment.due_date, Customer.company_name, Invoice.invoice_number)
    )
    query = _narrow(ctx.scope.apply_to_customer_records(query, Payment), Payment, f)
    if f.status == PaymentStatus.OVERDUE.value:
        query = query.where(Payment.due_date < today)
    elif f.status is not None:
        query = query.where(Payment.status == PaymentStatus(f.status))
    if f.search:  # the same fields as the Payments screen
        query = query.where(
            or_(
                customer_named(f.search, Payment.customer_id),
                contains(f.search, Invoice.invoice_number),
            )
        )
    rows: list[Sequence] = []
    ages: dict[str, list[Decimal]] = {a: [] for a in _AGES}
    for customer, city, phone, number, day, due, amount, received, person in (
        await ctx.session.execute(query.limit(ctx.limit))
    ).all():
        days = (today - due).days
        balance = amount - received
        ages[_age(days)].append(balance)
        rows.append(
            (
                customer,
                city,
                phone,
                number,
                day,
                due,
                max(days, 0),
                _age(days),
                amount,
                received,
                balance,
                person,
            )
        )
    table = Table(
        "Outstanding",
        [
            Column("Customer", width=32),
            Column("City", width=14, pdf=False),
            Column("Phone", width=15),
            Column("Invoice no", width=17),
            Column("Invoice date", "date", 13),
            Column("Due date", "date", 13),
            Column("Days late", "int", 10),
            Column("Age", width=13, pdf=False),
            Column("Bill (₹)", "money", 16, total=True),
            Column("Received (₹)", "money", 16, total=True),
            Column("Balance (₹)", "money", 16, total=True),
            Column("Executive", width=20),
        ],
        rows,
    )
    return table, [_count_and_sum("By days late", "Days late", ages)]


# ---------------------------------------------------------------------- expenses
async def expenses(ctx: ReportContext) -> tuple[Table, list[Table]]:
    f = ctx.filters
    since, _ = business_day_bounds_utc(f.start)
    _, until = business_day_bounds_utc(f.end)
    decider = aliased(User)
    query = (
        select(ExpenseClaim, User.name, Team.name, decider.name)
        .join(User, User.id == ExpenseClaim.user_id)
        .outerjoin(Team, Team.id == ExpenseClaim.team_id)
        .outerjoin(decider, decider.id == ExpenseClaim.approved_by)
        .where(ExpenseClaim.created_at >= since, ExpenseClaim.created_at < until)
        .order_by(ExpenseClaim.created_at, ExpenseClaim.id)
    )
    query = _narrow(ctx.scope.apply(query, ExpenseClaim), ExpenseClaim, f)
    if f.status is not None:
        query = query.where(ExpenseClaim.status == ExpenseStatus(f.status))
    if f.search:  # the same fields as the Expense Claims screen
        query = query.where(
            or_(
                contains(f.search, ExpenseClaim.description),
                user_named(f.search, ExpenseClaim.user_id),
            )
        )
    rows: list[Sequence] = []
    by_status: dict[str, list[Decimal]] = {_label(s.value): [] for s in ExpenseStatus}
    by_category: dict[str, list[Decimal]] = {}
    for claim, person, team, decided_by in (
        await ctx.session.execute(query.limit(ctx.limit))
    ).all():
        status, category = _label(claim.status.value), _label(claim.category.value)
        by_status[status].append(claim.amount)
        by_category.setdefault(category, []).append(claim.amount)
        rows.append(
            (
                _local(claim.created_at),
                person,
                team,
                category,
                claim.description,
                claim.amount,
                status,
                decided_by,
                _local(claim.approved_at),
                claim.rejection_reason,
                "Yes" if claim.receipt_url else "No",
            )
        )
    table = Table(
        "Expenses",
        [
            Column("Date", "date", 13),
            Column("Name", width=20),
            Column("Team", width=16),
            Column("Category", width=16),
            Column("Description", width=36),
            Column("Amount (₹)", "money", 15, total=True),
            Column("Status", width=11),
            Column("Decided by", width=18),
            Column("Decided on", "date", 13, pdf=False),
            Column("Rejection reason", width=22),
            Column("Bill", width=7),
        ],
        rows,
    )
    return table, [
        _count_and_sum("By status", "Status", by_status),
        _count_and_sum("By category", "Category", dict(sorted(by_category.items()))),
    ]


# ---------------------------------------------------------------------- attendance
async def _staff(ctx: ReportContext) -> list[User]:
    """Everyone the report is about, including people who never checked in."""
    f, scope = ctx.filters, ctx.scope
    if scope.is_executive:
        return [ctx.actor]
    people = await UserRepository(ctx.session).list_active_staff(
        None if scope.is_admin else scope.team_ids, me=ctx.actor.id
    )
    return [p for p in people if f.team_id in (None, p.team_id) and f.user_id in (None, p.id)]


async def attendance(ctx: ReportContext) -> tuple[Table, list[Table]]:
    f, today = ctx.filters, business_today()
    query = (
        select(Attendance, User, Team.name)
        .join(User, User.id == Attendance.user_id)
        .outerjoin(Team, Team.id == Attendance.team_id)
        .where(Attendance.work_date >= f.start, Attendance.work_date <= f.end)
        .order_by(User.name, User.id, Attendance.work_date)
    )
    query = _narrow(ctx.scope.apply(query, Attendance), Attendance, f)

    people: dict[UUID, User] = {p.id: p for p in await _staff(ctx)}
    seen: dict[UUID, list[Attendance]] = {}
    rows: list[Sequence] = []
    for day, person, team in (await ctx.session.execute(query.limit(ctx.limit))).all():
        people.setdefault(person.id, person)
        seen.setdefault(person.id, []).append(day)
        check_in, check_out = _local(day.check_in_at), _local(day.check_out_at)
        if day.status == AttendanceStatus.LEAVE.value:
            status = "Leave"
        elif check_out is not None:
            status = "Present"
        else:
            status = "On duty" if day.work_date == today else "No check-out"
        rows.append(
            (
                person.name,
                day.work_date,
                f"{day.work_date:%a}",
                team,
                status,
                check_in.time() if check_in else None,
                check_out.time() if check_out else None,
                day.worked_minutes,
                day.late_minutes or None,
                day.note,
            )
        )
    table = Table(
        "Attendance",
        [
            Column("Name", width=22),
            Column("Date", "date", 13),
            Column("Day", width=6),
            Column("Team", width=16),
            Column("Status", width=14),
            Column("Check-in", "time", 11),
            Column("Check-out", "time", 11),
            Column("Hours", "duration", 9, total=True),
            Column("Late (min)", "int", 11, total=True),
            Column("Note", width=30),
        ],
        rows,
    )

    calendar = await load_calendar(ctx.session, f.start, f.end)
    until = min(f.end, today - timedelta(days=1))  # today is not over yet
    summary: list[Sequence] = []
    for person in sorted(people.values(), key=lambda p: (p.name.lower(), str(p.id))):
        days = seen.get(person.id, [])
        present = [d for d in days if d.status != AttendanceStatus.LEAVE.value]
        joined = _local(person.created_at).date()
        expected = calendar.working_days(max(f.start, joined), until)
        missing = set(expected) - {d.work_date for d in days}
        summary.append(
            (
                person.name,
                len(present),
                len(days) - len(present),
                len(missing),
                sum(1 for d in present if d.late_minutes),
                sum(d.worked_minutes or 0 for d in present),
            )
        )
    return table, [
        Table(
            "By person",
            [
                Column("Name", width=24),
                Column("Present", "int", 10),
                Column("Leave", "int", 9),
                Column("No record", "int", 11),
                Column("Late days", "int", 11),
                Column("Hours", "duration", 10),
            ],
            summary,
        )
    ]
